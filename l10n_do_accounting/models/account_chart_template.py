import logging

from odoo import Command, models
from odoo.tools import SQL
from odoo.addons.account.models.chart_template import template

_logger = logging.getLogger(__name__)

# Odoo's l10n_do chart (17.0 to 19.0) puts the ITBIS of the 18% purchase taxes
# in the grid tax.16%, which is box III.17 of the IT-1 (ITBIS cobrado). Input
# ITBIS then shows as collected and is missing from the deductible total
# (III.25). The 16%, 9% and 8% purchase taxes have no grid at all.
# Reported as odoo/odoo#286563 (fix proposed in odoo/odoo#286565). Odoo 20.0
# already uses the grids below.
#
# Only lines that still carry the upstream value are changed, so this does
# nothing once Odoo ships the fix.
_DO_PURCHASE_ITBIS_GRIDS = {
    # ITBIS pagado en compras locales (III.22)
    "tax_18_purch": "tax.paid.purchase",
    "tax_18_purch_incl": "tax.paid.purchase",
    "tax_16_purch": "tax.paid.purchase",
    "tax_16_purch_incl": "tax.paid.purchase",
    "tax_9_purch": "tax.paid.purchase",
    "tax_9_purch_incl": "tax.paid.purchase",
    "tax_8_purch": "tax.paid.purchase",
    "tax_8_purch_incl": "tax.paid.purchase",
    # ITBIS pagado en servicios deducibles (III.23)
    "tax_18_purch_serv": "tax.paid.service",
    "tax_18_purch_serv_incl": "tax.paid.service",
    # ITBIS llevado al costo: posts to an expense account, not deductible
    "tax_18_property_cost": False,
    "tax_18_serv_cost": False,
}
_DO_WRONG_GRIDS = {"", "tax.16%"}
# Up to 18.0 the template writes a sign in front of each grid: + on the
# invoice line, - on the refund line. 19.0 writes the bare grid.
_SIGNED_GRIDS = False

# Spanish for the l10n_do tax names that are English and have no name@es.
_DO_TAX_NAMES_ES = {
    "ITBIS Exempt": "Exento ITBIS",
    "18% of 10%": "18% del 10%",
    "18% Cost Good": "18% ITBIS Costo Bienes",
    "18% Cost Serv.": "18% ITBIS Costo Serv.",
    "-15% ISR Fee": "-15% ISR Honorarios",
    "-15% ISR Rent.": "-15% ISR Alquileres",
    "-10% ISR Fee": "-10% ISR Honorarios",
    "-10% ISR Rent.": "-10% ISR Alquileres",
    "-2% ISR Transfer": "-2% ISR Transferencia",
    "-5% ISR Gov.": "-5% ISR Gub.",
    "Restaurant": "Restaurante",
    "Telecom": "Telecomunicaciones",
}
# l10n_do accounts without name@es
_DO_ACCOUNT_NAMES_ES = {
    "l10n_do_11010301": "Depósitos a Corto Plazo en RD$",
    "l10n_do_11010302": "Depósitos a Corto Plazo en US$",
    "l10n_do_21010200": "Cuentas por Pagar a Proveedores Locales",
    "l10n_do_33010100": "Utilidades de Ejercicios Anteriores",
    "l10n_do_61070100": "Gastos Financieros por Préstamos",
}


class AccountChartTemplate(models.AbstractModel):
    _inherit = "account.chart.template"

    def _deref_account_tags(self, template_code, tax_data):
        # runs on the parsed CSV, before Odoo turns grid names into tags
        if template_code == "do":
            self._l10n_do_fix_purchase_itbis_grids(tax_data)
            self._l10n_do_tax_spanish(tax_data)
        return super()._deref_account_tags(template_code, tax_data)

    @template("do", "account.account")
    def _get_do_account_account_es(self):
        return {xmlid: {"name@es": name} for xmlid, name in _DO_ACCOUNT_NAMES_ES.items()}

    def _l10n_do_tax_spanish(self, tax_data):
        """Spanish tax names, and Spanish invoice labels: l10n_do keeps the
        Spanish label in description@es, while the invoice prints
        invoice_label."""
        for values in tax_data.values():
            name_es = _DO_TAX_NAMES_ES.get(values.get("name"))
            if name_es and not values.get("name@es"):
                values["name@es"] = name_es
            if values.get("invoice_label") and values.get("description@es"):
                values.setdefault("invoice_label@es", values["description@es"])

    def _l10n_do_load_spanish(self):
        """Fill the Spanish names of existing DO companies from the chart.
        A field is filled only while it still has the chart's English value
        and no Spanish one, so renamed records and existing Spanish names
        are kept."""
        companies = self.env["res.company"].search([("chart_template", "=", "do")])
        langs = [
            code
            for code, _name in self.env["res.lang"].get_installed()
            if code.startswith("es")
        ]
        if not companies or not langs:
            return
        data = self._get_chart_template_data("do")
        fields_by_model = {
            "account.tax": ("name", "invoice_label"),
            "account.account": ("name",),
        }
        for company in companies:
            chart = self.sudo().with_company(company)
            for model, fnames in fields_by_model.items():
                for xmlid, values in data.get(model, {}).items():
                    todo = [
                        f for f in fnames if values.get(f) and values.get(f"{f}@es")
                    ]
                    if not todo:
                        continue
                    record = chart.ref(xmlid, raise_if_not_found=False)
                    if not record or record._name != model:
                        continue
                    for fname in todo:
                        english = record.with_context(lang="en_US")[fname]
                        if english != values[fname]:
                            continue
                        missing = [
                            lang
                            for lang in langs
                            if record.with_context(lang=lang)[fname] == english
                        ]
                        if missing:
                            self._l10n_do_set_translation(
                                record, fname, missing, values[f"{fname}@es"]
                            )

    def _l10n_do_fix_purchase_itbis_grids(self, tax_data):
        for xmlid, grid in _DO_PURCHASE_ITBIS_GRIDS.items():
            for command in tax_data.get(xmlid, {}).get("repartition_line_ids", []):
                if not (isinstance(command, (list, tuple)) and len(command) == 3):
                    continue
                values = command[2]
                if not isinstance(values, dict) or values.get("repartition_type") != "tax":
                    continue
                tags = values.get("tag_ids") or ""
                if not isinstance(tags, str):
                    continue
                if tags.lstrip("+-") not in _DO_WRONG_GRIDS:
                    continue
                if grid:
                    sign = ""
                    if _SIGNED_GRIDS:
                        sign = "-" if values.get("document_type") == "refund" else "+"
                    values["tag_ids"] = sign + grid
                elif tags:
                    values["tag_ids"] = [Command.clear()]

    def _l10n_do_set_translation(self, record, fname, langs, value):
        # Adds only these languages to the stored translations. A write in
        # Spanish would also replace the English original on a database
        # where English is not active.
        record.flush_recordset([fname])
        for lang in langs:
            self.env.cr.execute(
                SQL(
                    "UPDATE %s SET %s = COALESCE(%s, '{}'::jsonb)"
                    " || jsonb_build_object(%s, %s::text) WHERE id = %s",
                    SQL.identifier(record._table),
                    SQL.identifier(fname),
                    SQL.identifier(fname),
                    lang,
                    value,
                    record.id,
                )
            )
        record.invalidate_recordset([fname])

    def _l10n_do_fix_company_purchase_itbis_grids(self, companies=None):
        """Same fix on taxes already created, for a chart that was loaded
        before this module was installed. Only lines still carrying the
        upstream value change."""
        if companies is None:
            companies = self.env["res.company"].search([("chart_template", "=", "do")])
        country = self.env.ref("base.do")
        Tag = self.env["account.account.tag"].with_context(active_test=False, lang="en_US")
        for company in companies:
            chart = self.sudo().with_company(company)
            for xmlid, grid in _DO_PURCHASE_ITBIS_GRIDS.items():
                tax = chart.ref(xmlid, raise_if_not_found=False)
                if not tax:
                    continue
                for line in tax.repartition_line_ids:
                    if line.repartition_type != "tax":
                        continue
                    current = {name.lstrip("+-") for name in line.with_context(lang="en_US").tag_ids.mapped("name")}
                    if not current <= {"tax.16%"}:
                        continue
                    if not grid:
                        if current:
                            line.tag_ids = [Command.clear()]
                        continue
                    name = grid
                    if _SIGNED_GRIDS:
                        name = ("-" if line.document_type == "refund" else "+") + grid
                    tag = Tag.search([
                        ("name", "=", name),
                        ("applicability", "=", "taxes"),
                        ("country_id", "=", country.id),
                    ], limit=1)
                    if not tag:
                        _logger.warning("l10n_do_accounting: tax grid %s not found", name)
                        continue
                    line.tag_ids = [Command.set(tag.ids)]
