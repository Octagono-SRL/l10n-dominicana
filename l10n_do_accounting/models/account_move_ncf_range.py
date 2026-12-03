"""NCF ranges in the invoice: which number and expiration date it gets when it is confirmed.

Only when the company turned "Usar rangos de la DGII" on; otherwise every method here leaves the numbering
exactly as it is.
"""
from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .l10n_do_ncf_range import MENU_PATH, PURCHASE_PREFIXES, format_ncf


class AccountMove(models.Model):
    _inherit = "account.move"

    l10n_do_ncf_range_id = fields.Many2one(
        "l10n_do.ncf.range", string="Rango de NCF", copy=False, readonly=True, index="btree_not_null",
    )
    l10n_do_ncf_range_message = fields.Char(compute="_compute_l10n_do_ncf_range_message")
    l10n_do_ncf_range_blocked = fields.Boolean(compute="_compute_l10n_do_ncf_range_message")

    def _l10n_do_ncf_range_issued_by_us(self):
        """Does this company give the number (sales, and its own purchase documents B11/B13/B17/E41/E43/E47)?"""
        self.ensure_one()
        prefix = self.l10n_latam_document_type_id.doc_code_prefix or ""
        if self.move_type in ("out_invoice", "out_refund"):
            return True
        if self.move_type == "in_invoice":
            return prefix in PURCHASE_PREFIXES
        if self.move_type == "in_refund":
            # credit note of one of our own purchase documents
            return (self.reversed_entry_id.l10n_latam_document_type_id.doc_code_prefix or "") in PURCHASE_PREFIXES
        return False

    def _l10n_do_ncf_range_applies(self):
        """Is this document numbered from the company's NCF ranges?"""
        self.ensure_one()
        return bool(
            self.company_id.l10n_do_ncf_range_enabled
            and self.country_code == "DO"
            and self.l10n_latam_use_documents
            and self.l10n_latam_document_type_id.l10n_do_ncf_type
            and self.l10n_latam_document_type_id.doc_code_prefix
            and not self.l10n_latam_manual_document_number
            and self._l10n_do_ncf_range_issued_by_us()
        )

    # ------------------------------------------------------------------ numbering
    # the base dependencies repeated (a decorated override replaces them) plus the company setting,
    # so a draft opened before the setting changed is computed again
    @api.depends(
        "journal_id.l10n_latam_use_documents",
        "l10n_latam_manual_document_number",
        "l10n_latam_document_type_id",
        "company_id",
        "company_id.l10n_do_ncf_range_enabled",
    )
    def _compute_l10n_do_enable_first_sequence(self):
        # the first number comes from the range: never typed by hand (first invoice, new expiration date)
        super()._compute_l10n_do_enable_first_sequence()
        for move in self:
            if move.l10n_do_enable_first_sequence and move._l10n_do_ncf_range_applies():
                move.l10n_do_enable_first_sequence = False

    @api.depends("l10n_do_ncf_expiration_date", "journal_id", "company_id.l10n_do_ncf_range_enabled")
    def _compute_l10n_do_show_expiration_date_msg(self):
        super()._compute_l10n_do_show_expiration_date_msg()
        for move in self:
            if move.l10n_do_show_expiration_date_msg and move._l10n_do_ncf_range_applies():
                move.l10n_do_show_expiration_date_msg = False

    def _compute_l10n_latam_manual_document_number(self):
        # the journal's expiration date is written here every time this recomputes, even after posting:
        # a document numbered from a range keeps the date of its range
        super()._compute_l10n_latam_manual_document_number()
        for move in self:
            record = move.l10n_do_ncf_range_id
            if record and move.l10n_do_ncf_expiration_date != record.date_expiration:
                move.l10n_do_ncf_expiration_date = record.date_expiration

    def _set_next_sequence(self):
        if not (self.env.context.get("is_l10n_do_seq") and self._l10n_do_ncf_range_applies()):
            return super()._set_next_sequence()
        numbered_before = self.l10n_do_fiscal_number
        result = super()._set_next_sequence()  # "last issued + 1", under the row lock of the numbering
        if self.l10n_do_fiscal_number and not numbered_before:
            self._l10n_do_ncf_range_assign()
        return result

    def _l10n_do_ncf_range_date(self):
        return self.invoice_date or self.date or fields.Date.context_today(self)

    def _l10n_do_ncf_range_assign(self):
        """Move the number just given into a usable range (or refuse) and take that range's expiration date."""
        self.ensure_one()
        Range = self.env["l10n_do.ncf.range"]
        document_type = self.l10n_latam_document_type_id
        on_date = self._l10n_do_ncf_range_date()
        number = self.l10n_do_sequence_number
        record, final = Range._l10n_do_find(self.company_id, document_type, number, on_date)
        if not record:
            raise UserError(Range._l10n_do_unavailable_message(self.company_id, document_type, number, on_date))
        if record._missing_expiration():
            raise UserError(_("El rango %(range)s no tiene fecha de vencimiento: complétela en %(menu)s antes de "
                              "confirmar.", range=record.display_name, menu=MENU_PATH))
        if final != number:
            self.l10n_do_fiscal_number = document_type._format_document_number(
                format_ncf(document_type.doc_code_prefix, final))
            self._compute_split_sequence()
        self.l10n_do_ncf_range_id = record
        self.l10n_do_ncf_expiration_date = record.date_expiration

    def _post(self, soft=True):
        posted = super()._post(soft)
        for move in posted:
            if move.l10n_do_fiscal_number and move._l10n_do_ncf_range_applies():
                move._l10n_do_ncf_range_resync()
        return posted

    def _l10n_do_ncf_range_resync(self):
        """A document confirmed again with the number it already had: its range and date must still hold.

        Its expiration date is stored on the invoice and only refreshed when the journal or the type change,
        so a draft kept from before a new authorization would carry a date the DGII rejects.
        """
        self.ensure_one()
        number = self.l10n_do_sequence_number
        record = self.l10n_do_ncf_range_id
        if not record or not record.number_from <= number <= record.number_to:
            record = self.env["l10n_do.ncf.range"].sudo().with_context(active_test=False).search([
                ("company_id", "=", self.company_id.id),
                ("document_type_id", "=", self.l10n_latam_document_type_id.id),
                ("number_from", "<=", number), ("number_to", ">=", number),
            ], order="active desc", limit=1)
        if not record:
            return  # numbered before the ranges were turned on
        on_date = self._l10n_do_ncf_range_date()
        if record.date_expiration and on_date > record.date_expiration:
            raise UserError(_(
                "%(number)s es del rango %(range)s, que venció el %(date)s: ya no se puede emitir con fecha "
                "%(invoice_date)s.", number=self.l10n_do_fiscal_number, range=record.display_name,
                date=record.date_expiration.strftime("%d/%m/%Y"), invoice_date=on_date.strftime("%d/%m/%Y"),
            ))
        if self.l10n_do_ncf_range_id != record:
            self.l10n_do_ncf_range_id = record
        if self.l10n_do_ncf_expiration_date != record.date_expiration:
            self.l10n_do_ncf_expiration_date = record.date_expiration

    # ------------------------------------------------------------------ message on the draft
    @api.depends("company_id.l10n_do_ncf_range_enabled", "journal_id", "l10n_latam_document_type_id", "move_type",
                 "invoice_date", "state", "l10n_do_fiscal_number")
    def _compute_l10n_do_ncf_range_message(self):
        Range = self.env["l10n_do.ncf.range"]
        for move in self:
            message, blocked = False, False
            if (move.state == "draft" and not move.l10n_do_fiscal_number and move.l10n_latam_document_type_id
                    and move._l10n_do_ncf_range_applies()):
                preview = Range._l10n_do_preview(
                    move.company_id, move.l10n_latam_document_type_id, move.move_type,
                    move._l10n_do_ncf_range_date(), exclude_id=move._origin.id,
                )
                message = preview["error"] or preview["warning"]
                blocked = bool(preview["error"])
            move.l10n_do_ncf_range_message = message
            move.l10n_do_ncf_range_blocked = blocked
