"""Where the NCF ranges show up besides their own list: the company setting, the document type and the journal."""
from odoo import _, fields, models
from odoo.exceptions import ValidationError

from .l10n_do_ncf_range import PURCHASE_PREFIXES


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_do_ncf_range_enabled = fields.Boolean(
        string="Usar rangos de la DGII",
        help="Numera los comprobantes con los rangos de Contabilidad > Configuración > DGII > Rangos de NCF: pasa "
             "solo al siguiente rango activo al agotarse uno, respeta sus fechas y no deja confirmar sin un rango "
             "vigente.",
    )
    l10n_do_ncf_range_user_id = fields.Many2one(
        "res.users", string="Responsable de secuencias",
        help="Recibe los avisos de rangos por agotarse o por vencer. Vacío: los administradores de contabilidad.",
    )
    l10n_do_ncf_range_expiry_days = fields.Integer(
        string="Avisar del vencimiento con (días)", default=30,
        help="Días antes del vencimiento de un rango en los que se avisa, si no hay otro activo después.",
    )

    def write(self, vals):
        if vals.get("l10n_do_ncf_range_enabled"):
            self.filtered(lambda c: not c.l10n_do_ncf_range_enabled)._l10n_do_ncf_range_check_activation()
        return super().write(vals)

    def _l10n_do_ncf_range_types_in_use(self):
        """[(document type, move type)] the company numbers itself today.

        Only the family it issues now: e-CF for an e-CF issuer, series B otherwise (a company that moved to e-CF
        still has its old B documents).
        """
        self.ensure_one()
        self.env["account.move"].flush_model()
        self.env.cr.execute(
            """
            SELECT DISTINCT m.l10n_latam_document_type_id, m.move_type FROM account_move m
            JOIN l10n_latam_document_type d ON d.id = m.l10n_latam_document_type_id
            WHERE m.company_id = %s
              AND m.l10n_do_fiscal_number IS NOT NULL AND m.l10n_do_fiscal_number != ''
              AND COALESCE(m.l10n_latam_manual_document_number, FALSE) = FALSE
              AND d.l10n_do_ncf_type IS NOT NULL
              -- only what the company issues itself: suppliers' documents carry their own numbers
              AND (m.move_type IN ('out_invoice', 'out_refund')
                   OR (m.move_type = 'in_invoice' AND d.doc_code_prefix IN %s))
            """,
            (self.id, PURCHASE_PREFIXES),
        )
        electronic = bool(self.l10n_do_ecf_issuer)
        result = []
        for document_type_id, move_type in self.env.cr.fetchall():
            document_type = self.env["l10n_latam.document.type"].browse(document_type_id)
            if (document_type.l10n_do_ncf_type or "").startswith("e-") == electronic:
                result.append((document_type, move_type))
        return result

    def _l10n_do_ncf_range_check_activation(self):
        """Refuse to turn the ranges on while a type the company issues could not get its next number."""
        Range = self.env["l10n_do.ncf.range"].sudo()
        today = fields.Date.context_today(self)
        problems = []
        for company in self:
            for document_type, move_type in company._l10n_do_ncf_range_types_in_use():
                preview = Range._l10n_do_preview(company, document_type, move_type, today)
                if preview["error"]:
                    problems.append("%s: %s" % (company.name, preview["error"]))
            for record in Range.search([("company_id", "=", company.id), ("needs_review", "=", True)]):
                problems.append(_("%(company)s: el rango %(range)s está «Por revisar»: %(note)s",
                                  company=company.name, range=record.display_name, note=record.review_note or ""))
        if problems:
            raise ValidationError(
                _("Todavía no se pueden usar los rangos de la DGII:") + "\n\n- "
                + "\n- ".join(dict.fromkeys(problems))
            )


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    l10n_do_ncf_range_enabled = fields.Boolean(related="company_id.l10n_do_ncf_range_enabled", readonly=False)
    l10n_do_ncf_range_user_id = fields.Many2one(related="company_id.l10n_do_ncf_range_user_id", readonly=False)
    l10n_do_ncf_range_expiry_days = fields.Integer(related="company_id.l10n_do_ncf_range_expiry_days",
                                                   readonly=False)


class L10nLatamDocumentType(models.Model):
    _inherit = "l10n_latam.document.type"

    # archived (inactive) lines too: activating one is how a new authorization is put to use
    l10n_do_ncf_range_ids = fields.One2many(
        "l10n_do.ncf.range", "document_type_id", string="Rangos de NCF", context={"active_test": False},
    )


class AccountJournal(models.Model):
    _inherit = "account.journal"

    l10n_do_ncf_range_ids = fields.Many2many(
        "l10n_do.ncf.range", string="Rangos de NCF", compute="_compute_l10n_do_ncf_range_ids",
    )

    def _compute_l10n_do_ncf_range_ids(self):
        Range = self.env["l10n_do.ncf.range"].with_context(active_test=False)
        for journal in self:
            types = journal.l10n_do_document_type_ids.l10n_latam_document_type_id
            journal.l10n_do_ncf_range_ids = Range.search([
                ("company_id", "=", journal.company_id.id), ("document_type_id", "in", types.ids),
            ]) if types else Range

    def action_l10n_do_open_ncf_ranges(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id("l10n_do_accounting.l10n_do_ncf_range_action")
        action["domain"] = [("company_id", "=", self.company_id.id)]
        action["context"] = {"default_company_id": self.company_id.id, "search_default_group_type": 1}
        return action
