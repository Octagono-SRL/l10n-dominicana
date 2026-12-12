import logging

from odoo import Command, models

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


class AccountChartTemplate(models.AbstractModel):
    _inherit = "account.chart.template"

    def _deref_account_tags(self, template_code, tax_data):
        # runs on the parsed CSV, before Odoo turns grid names into tags
        if template_code == "do":
            self._l10n_do_fix_purchase_itbis_grids(tax_data)
        return super()._deref_account_tags(template_code, tax_data)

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

    def _l10n_do_fix_company_purchase_itbis_grids(self, companies=None):
        """Same fix on taxes already created, for a chart that was loaded
        before this module was installed. Only lines still carrying the
        upstream value change."""
        if companies is None:
            companies = self.env["res.company"].search([("chart_template", "=", "do")])
        country = self.env.ref("base.do")
        Tag = self.env["account.account.tag"].with_context(active_test=False, lang="en_US")
        for company in companies:
            chart = self.with_company(company)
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
