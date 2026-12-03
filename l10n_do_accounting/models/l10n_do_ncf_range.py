"""NCF ranges authorized by the DGII (series B and e-CF), used one after the other when the company turns them on.

Without the company setting nothing here takes part in the numbering: numbering stays "last issued + 1" with the
journal's expiration date.

With it, the number picked must fall in a range that is active, already started and not expired on the invoice
date; otherwise it moves to the start of the next such range (so ranges need not follow each other), and when
there is none the invoice is not confirmed. The invoice takes the expiration date of its own range.
"""
import logging
import math
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)

# documents the company issues itself when it buys (informal, minor expenses, payments abroad)
PURCHASE_PREFIXES = ("B11", "B13", "B17", "E41", "E43", "E47")
# the DGII sets no expiration date for consumer invoices and credit notes
NO_EXPIRATION_PREFIXES = ("B02", "B04", "E32", "E34")
CREDIT_NOTE_TYPES = ("credit_note", "e-credit_note")
ALERT_SHARE = 0.10  # same default as the DGII CSV import: warn when the last 10 % is left
MENU_PATH = "Contabilidad > Configuración > DGII > Rangos de NCF"


def number_digits(prefix):
    """Digits after the prefix: 10 in an e-NCF (E310000000001), 8 in a series B NCF (B0100000001)."""
    return 10 if (prefix or "").upper().startswith("E") else 8


def format_ncf(prefix, number):
    return "%s%0*d" % (prefix, number_digits(prefix), number)


def default_alert(number_from, number_to):
    quantity = number_to - number_from + 1
    return max(number_from, number_to - math.ceil(quantity * ALERT_SHARE))


class L10nDoNcfRange(models.Model):
    _name = "l10n_do.ncf.range"
    _description = "Rango de NCF autorizado por la DGII"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "company_id, doc_code_prefix, number_from"

    company_id = fields.Many2one(
        "res.company", string="Empresa", required=True, index=True, default=lambda self: self.env.company,
        tracking=True,
    )
    document_type_id = fields.Many2one(
        "l10n_latam.document.type", string="Tipo de comprobante", required=True, tracking=True, index=True,
        ondelete="cascade",
        domain="[('country_id.code', '=', 'DO'), ('l10n_do_ncf_type', '!=', False)]",
    )
    doc_code_prefix = fields.Char(related="document_type_id.doc_code_prefix", store=True, string="Tipo")
    number_from = fields.Integer(string="Desde", required=True, tracking=True)
    number_to = fields.Integer(string="Número máximo", required=True, tracking=True)
    number_start = fields.Integer(
        string="Empezar en", tracking=True,
        help="Primer número que Odoo usa de este rango. Para una empresa que viene de otro sistema a mitad de "
             "rango; vacío: desde el inicio del rango.",
    )
    number_next = fields.Integer(
        string="Siguiente número", compute="_compute_usage", inverse="_inverse_number_next",
        help="El próximo número que se usará de este rango. Se puede adelantar (por ejemplo, al venir de otro "
             "sistema), nunca atrasar por debajo de lo ya emitido.",
    )
    encf_from = fields.Char(string="Primer NCF", compute="_compute_encf")
    encf_to = fields.Char(string="Último NCF", compute="_compute_encf")
    date_start = fields.Date(
        string="Vigente desde", tracking=True,
        help="No se usa para facturas con fecha anterior. Vacío: desde siempre.",
    )
    date_expiration = fields.Date(
        string="Vence", tracking=True,
        help="Fecha de vencimiento que la DGII autorizó para este rango. No se usa para facturas con fecha "
             "posterior. B02, B04, E32 y E34 no tienen.",
    )
    alert_number = fields.Integer(
        string="NCF de alerta", tracking=True,
        help="Al llegar a este número Odoo avisa que el rango se está agotando (si no hay otro rango activo "
             "después).",
    )
    active = fields.Boolean(
        string="Activa", default=True, tracking=True,
        help="Solo se usan los rangos activos. Al agotarse uno, Odoo pasa solo al siguiente rango activo.",
    )
    needs_review = fields.Boolean(
        string="Por revisar", tracking=True,
        help="Creado a partir de la configuración anterior con datos dudosos: revíselo antes de activar los rangos.",
    )
    review_note = fields.Text(string="Qué revisar")

    last_used = fields.Integer(string="Último usado", compute="_compute_usage")
    remaining = fields.Integer(string="Disponibles", compute="_compute_usage")
    state = fields.Selection(
        [("available", "Disponible"), ("in_use", "En uso"), ("exhausted", "Agotado"), ("expired", "Vencido")],
        string="Estado", compute="_compute_usage",
    )

    # ------------------------------------------------------------------ display
    @api.depends("doc_code_prefix", "number_from", "number_to")
    def _compute_encf(self):
        for record in self:
            prefix = record.doc_code_prefix or ""
            record.encf_from = prefix and format_ncf(prefix, record.number_from)
            record.encf_to = prefix and format_ncf(prefix, record.number_to)

    @api.depends("doc_code_prefix", "number_from", "number_to")
    def _compute_display_name(self):
        for record in self:
            record.display_name = "%s %s – %s" % (record.doc_code_prefix or "", record.number_from, record.number_to)

    def _usage_by_range(self):
        """{range id: highest number this company already gave out inside the range (0 if none)}."""
        result = {}
        for record in self:
            # a line being added (inside the document type form) has new ids: nothing issued yet
            company_id = record.company_id._origin.id
            type_id = record.document_type_id._origin.id
            if not (record._origin.id and company_id and type_id):
                result[record.id] = 0
                continue
            # only what this company issued: a supplier's document (a bill, or a supplier credit note) carries
            # the supplier's own numbers, and bills migrated from older versions are not marked as typed by hand
            purchase = record.doc_code_prefix in PURCHASE_PREFIXES
            own = ("in_invoice", "in_refund") if purchase else ("out_invoice", "out_refund")
            self.env.cr.execute(
                """
                SELECT MAX(m.l10n_do_sequence_number) FROM account_move m
                WHERE m.company_id = %s AND m.l10n_latam_document_type_id = %s
                  AND m.l10n_do_fiscal_number IS NOT NULL AND m.l10n_do_fiscal_number != ''
                  AND COALESCE(m.l10n_latam_manual_document_number, FALSE) = FALSE
                  AND m.l10n_do_sequence_number BETWEEN %s AND %s
                  AND (m.move_type IN %s OR (
                        m.move_type = 'in_refund' AND EXISTS (
                            SELECT 1 FROM account_move o
                            JOIN l10n_latam_document_type d ON d.id = o.l10n_latam_document_type_id
                            WHERE o.id = m.reversed_entry_id AND d.doc_code_prefix IN %s)))
                """,
                (company_id, type_id, record.number_from, record.number_to, own, PURCHASE_PREFIXES),
            )
            result[record.id] = self.env.cr.fetchone()[0] or 0
        return result

    def _first_number(self):
        """First number of the range Odoo may use: its start, or later when the company began mid-range."""
        self.ensure_one()
        return max(self.number_from, self.number_start or 0)

    @api.depends("number_from", "number_to", "number_start", "date_expiration", "company_id", "document_type_id")
    def _compute_usage(self):
        self.env["account.move"].flush_model(["l10n_do_sequence_number", "l10n_do_fiscal_number"])
        usage = self._usage_by_range()
        today = fields.Date.context_today(self)
        for record in self:
            last = usage.get(record.id, 0)
            first = record._first_number()
            record.last_used = last
            following = max(last + 1, first)
            record.number_next = following if following <= record.number_to else 0
            record.remaining = max(0, record.number_to - following + 1)
            if following > record.number_to:
                record.state = "exhausted"
            elif record.date_expiration and record.date_expiration < today:
                record.state = "expired"
            elif last:
                record.state = "in_use"
            else:
                record.state = "available"

    def _inverse_number_next(self):
        for record in self:
            if not record.number_next:
                continue
            usage = record._usage_by_range().get(record.id, 0) if record.id else 0
            if not record.number_from <= record.number_next <= record.number_to:
                raise ValidationError(_(
                    "%(range)s: el siguiente número (%(next)s) tiene que estar entre %(start)s y %(end)s.",
                    range=record.display_name, next=record.number_next,
                    start=record.number_from, end=record.number_to,
                ))
            if record.number_next <= usage:
                raise ValidationError(_(
                    "%(range)s: ya se emitió hasta el %(last)s; el siguiente número no puede ser %(next)s.",
                    range=record.display_name, last=usage, next=record.number_next,
                ))
            record.number_start = record.number_next if record.number_next > record.number_from else 0

    # ------------------------------------------------------------------ defaults
    @api.model_create_multi
    def create(self, vals_list):
        # a range typed by hand warns at the last 10 % too, like one loaded from the DGII CSV
        for vals in vals_list:
            if not vals.get("alert_number") and vals.get("number_from") and vals.get("number_to"):
                vals["alert_number"] = default_alert(vals["number_from"], vals["number_to"])
        return super().create(vals_list)

    @api.onchange("number_from", "number_to")
    def _onchange_numbers_default_alert(self):
        for record in self:
            if record.number_from and record.number_to and record.number_to >= record.number_from and not (
                    record.number_from <= (record.alert_number or 0) <= record.number_to):
                record.alert_number = default_alert(record.number_from, record.number_to)

    # ------------------------------------------------------------------ checks
    @api.constrains("number_from", "number_to", "number_start", "alert_number", "company_id", "document_type_id",
                    "active")
    def _check_numbers(self):
        for record in self:
            digits = number_digits(record.doc_code_prefix)
            if record.number_from < 1:
                raise ValidationError(_("%s: el rango empieza en 1 o más.") % record.display_name)
            if record.number_to < record.number_from:
                raise ValidationError(_("%s: el rango termina antes de empezar.") % record.display_name)
            if record.number_to >= 10 ** digits:
                raise ValidationError(_("%(range)s: un NCF %(prefix)s tiene %(digits)s dígitos.",
                                        range=record.display_name, prefix=record.doc_code_prefix, digits=digits))
            if record.alert_number and not record.number_from <= record.alert_number <= record.number_to:
                raise ValidationError(_(
                    "%(range)s: el NCF de alerta (%(alert)s) tiene que estar entre %(start)s y %(end)s.",
                    range=record.display_name, alert=record.alert_number,
                    start=record.number_from, end=record.number_to,
                ))
            if record.number_start and not record.number_from <= record.number_start <= record.number_to:
                raise ValidationError(_(
                    "%(range)s: «Empezar en» (%(first)s) tiene que estar entre %(start)s y %(end)s.",
                    range=record.display_name, first=record.number_start,
                    start=record.number_from, end=record.number_to,
                ))
            if not record.active:
                continue
            overlap = self.sudo().with_context(active_test=True).search([
                ("id", "!=", record.id),
                ("company_id", "=", record.company_id.id),
                ("document_type_id", "=", record.document_type_id.id),
                ("number_from", "<=", record.number_to),
                ("number_to", ">=", record.number_from),
            ], limit=1)
            if overlap:
                raise ValidationError(_(
                    "El rango %(range)s se cruza con %(other)s de la misma empresa. Desactive uno de los dos.",
                    range=record.display_name, other=overlap.display_name,
                ))

    def _missing_expiration(self):
        self.ensure_one()
        return not self.date_expiration and (self.doc_code_prefix or "") not in NO_EXPIRATION_PREFIXES

    # ------------------------------------------------------------------ numbering
    @api.model
    def _l10n_do_ranges(self, company, document_type):
        return self.sudo().search([
            ("company_id", "=", company.id), ("document_type_id", "=", document_type.id),
        ], order="number_from")

    @api.model
    def _l10n_do_find(self, company, document_type, number, on_date):
        """(range, number to use): the first range usable on `on_date` that still has `number` or a later one.

        The number moves forward to the first usable number of that range when it falls before it (ranges need not
        follow each other). Returns an empty recordset and None when no range can give a number.
        """
        for record in self._l10n_do_ranges(company, document_type):
            if record.number_to < max(number, record._first_number()):
                continue
            if record.date_start and on_date < record.date_start:
                continue
            if record.date_expiration and on_date > record.date_expiration:
                continue
            return record, max(number, record._first_number())
        return self.browse(), None

    @api.model
    def _l10n_do_unavailable_message(self, company, document_type, number, on_date):
        """Why no range can give `number` on `on_date`, in words for the person confirming the invoice."""
        prefix = document_type.doc_code_prefix or document_type.display_name
        ranges = self._l10n_do_ranges(company, document_type)
        later = ranges.filtered(lambda r: r.number_to >= max(number, r._first_number()))
        date_text = on_date.strftime("%d/%m/%Y")
        if not ranges:
            reason = _("La empresa no tiene ningún rango activo de %s.") % prefix
        elif not later:
            reason = _("Se agotaron los rangos de %(prefix)s (el último autorizado llega a %(last)s).",
                       prefix=prefix, last=ranges[-1].number_to)
        elif all(r.date_start and on_date < r.date_start for r in later):
            first = later[0]
            reason = _("El siguiente rango de %(prefix)s (%(range)s) empieza el %(date)s.", prefix=prefix,
                       range=first.display_name, date=first.date_start.strftime("%d/%m/%Y"))
        else:
            expired = later.filtered(lambda r: r.date_expiration and on_date > r.date_expiration)
            reason = _("El rango de %(prefix)s venció el %(date)s.", prefix=prefix,
                       date=(expired or later)[0].date_expiration.strftime("%d/%m/%Y")) if expired else _(
                "Ningún rango de %s sirve para esa fecha.") % prefix
        return _(
            "No se puede confirmar este comprobante %(prefix)s con fecha %(date)s: %(reason)s "
            "Agregue y active el nuevo rango autorizado por la DGII en %(menu)s.",
            prefix=prefix, date=date_text, reason=reason, menu=MENU_PATH,
        )

    @api.model
    def _l10n_do_last_issued(self, company, document_type, move_type, exclude_id=None):
        """Highest number the numbering would continue from (same filters as _get_last_sequence_domain)."""
        query = """
            SELECT MAX(l10n_do_sequence_number) FROM account_move
            WHERE company_id = %s AND l10n_latam_document_type_id = %s
              AND l10n_do_sequence_prefix IS NOT NULL AND l10n_do_sequence_prefix != ''
        """
        params = [company.id, document_type.id]
        if move_type == "in_refund" or document_type.l10n_do_ncf_type in CREDIT_NOTE_TYPES:
            # one credit note range for the credit notes of sales and of our own purchase documents
            query += " AND COALESCE(l10n_latam_manual_document_number, FALSE) = FALSE"
        else:
            query += " AND move_type = %s"
            params.append(move_type)
        if exclude_id:
            query += " AND id != %s"
            params.append(exclude_id)
        self.env["account.move"].flush_model(["l10n_do_sequence_number", "l10n_do_sequence_prefix"])
        self.env.cr.execute(query, params)
        return self.env.cr.fetchone()[0] or 0

    @api.model
    def _l10n_do_preview(self, company, document_type, move_type, on_date, exclude_id=None):
        """What the next document of this type would get, without reserving anything.

        {"range", "number", "error", "warning", "remaining"}: error when it could not be confirmed, warning
        when its range is in the alert zone and no other range is loaded after it.
        """
        number = self._l10n_do_last_issued(company, document_type, move_type, exclude_id) + 1
        record, final = self._l10n_do_find(company, document_type, number, on_date)
        result = {"range": record, "number": final, "error": False, "warning": False, "remaining": 0}
        if not record:
            result["error"] = self._l10n_do_unavailable_message(company, document_type, number, on_date)
            return result
        result["remaining"] = record.number_to - final + 1
        if record._missing_expiration():
            result["error"] = _("El rango %(range)s no tiene fecha de vencimiento: complétela en %(menu)s antes de "
                                "facturar.", range=record.display_name, menu=MENU_PATH)
        elif record.alert_number and final >= record.alert_number and not record._l10n_do_has_successor(on_date):
            result["warning"] = _("Quedan %(left)s números de %(prefix)s autorizados (rango %(range)s).",
                                  left=result["remaining"], prefix=record.doc_code_prefix, range=record.display_name)
        return result

    def _l10n_do_has_successor(self, on_date):
        """Is another active range loaded that can continue after this one (not expired by then)?"""
        self.ensure_one()
        return bool(self._l10n_do_ranges(self.company_id, self.document_type_id).filtered(
            lambda r: r.number_from > self.number_to
            and not (r.date_expiration and r.date_expiration < on_date)
        ))

    @api.model
    def _l10n_do_type_move_type(self, company, document_type):
        """Move type the company issues this type with (out_invoice unless a credit note or a purchase type)."""
        if document_type.l10n_do_ncf_type in CREDIT_NOTE_TYPES:
            return "out_refund"
        if (document_type.doc_code_prefix or "") in PURCHASE_PREFIXES:
            return "in_invoice"
        return "out_invoice"

    # ------------------------------------------------------------------ alerts (cron)
    def _l10n_do_alert_users(self):
        self.ensure_one()
        company = self.company_id
        if company.l10n_do_ncf_range_user_id:
            return company.l10n_do_ncf_range_user_id
        Users = self.env["res.users"].sudo()
        groups_field = "all_group_ids" if "all_group_ids" in Users._fields else "groups_id"
        return Users.search([
            (groups_field, "in", self.env.ref("account.group_account_manager").id),
            ("company_ids", "in", company.id),
            ("share", "=", False),
        ])

    def _l10n_do_schedule_alert(self, summary, note):
        self.ensure_one()
        activity_type = self.env.ref("mail.mail_activity_data_warning", raise_if_not_found=False) or self.env.ref(
            "mail.mail_activity_data_todo")
        existing = self.env["mail.activity"].sudo().search([
            ("res_model", "=", self._name), ("res_id", "=", self.id), ("summary", "=", summary),
        ])
        created = 0
        for user in self._l10n_do_alert_users() - existing.user_id:
            self.sudo().activity_schedule(
                activity_type_id=activity_type.id, summary=summary, note=note, user_id=user.id,
                date_deadline=fields.Date.context_today(self),
            )
            created += 1
        return created

    @api.model
    def _cron_l10n_do_ncf_range_alerts(self):
        """Warn (activity) when the range in use is nearly used up or about to expire and nothing follows it."""
        today = fields.Date.context_today(self)
        companies = self.env["res.company"].sudo().search([("l10n_do_ncf_range_enabled", "=", True)])
        for record in self.sudo().search([("company_id", "in", companies.ids)]):
            if record.state not in ("available", "in_use") or record._l10n_do_has_successor(today):
                continue
            if record.date_start and record.date_start > today:
                continue
            if record.alert_number and record.last_used >= record.alert_number:
                record._l10n_do_schedule_alert(
                    _("Rango %s por agotarse") % record.display_name,
                    _("Quedan %(left)s números de %(prefix)s. Solicite un nuevo rango a la DGII y agréguelo en "
                      "Odoo antes de que se acabe.", left=record.remaining, prefix=record.doc_code_prefix),
                )
            days = record.company_id.l10n_do_ncf_range_expiry_days
            if record.date_expiration and days and record.date_expiration <= today + timedelta(days=days):
                record._l10n_do_schedule_alert(
                    _("Rango %s vence pronto") % record.display_name,
                    _("El rango vence el %(date)s y no hay otro activo después. Solicite uno nuevo a la DGII.",
                      date=record.date_expiration.strftime("%d/%m/%Y")),
                )
