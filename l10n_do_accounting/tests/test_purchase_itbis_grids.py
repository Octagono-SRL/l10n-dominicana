from odoo.tests import tagged

from .common import L10nDOTestsCommon

EXPECTED = {
    "tax_18_purch": "tax.paid.purchase",
    "tax_18_purch_incl": "tax.paid.purchase",
    "tax_16_purch": "tax.paid.purchase",
    "tax_16_purch_incl": "tax.paid.purchase",
    "tax_9_purch": "tax.paid.purchase",
    "tax_9_purch_incl": "tax.paid.purchase",
    "tax_8_purch": "tax.paid.purchase",
    "tax_8_purch_incl": "tax.paid.purchase",
    "tax_18_purch_serv": "tax.paid.service",
    "tax_18_purch_serv_incl": "tax.paid.service",
    "tax_18_property_cost": None,
    "tax_18_serv_cost": None,
}


@tagged("post_install", "-at_install")
class TestPurchaseItbisGrids(L10nDOTestsCommon):
    def _tax(self, xmlid):
        company = self.company_data["company"]
        return (
            self.env["account.chart.template"]
            .with_company(company)
            .ref(xmlid, raise_if_not_found=False)
        )

    def test_purchase_itbis_grids(self):
        checked = 0
        for xmlid, grid in EXPECTED.items():
            tax = self._tax(xmlid)
            if not tax:
                continue  # not every branch has every tax
            checked += 1
            tax_lines = tax.repartition_line_ids.filtered(
                lambda l: l.repartition_type == "tax"
            )
            self.assertEqual(len(tax_lines), 2, xmlid)
            for line in tax_lines:
                names = {name.lstrip("+-") for name in line.tag_ids.mapped("name")}
                self.assertEqual(
                    names, {grid} if grid else set(), f"{xmlid} {line.document_type}"
                )
        self.assertGreaterEqual(checked, 7)

    def test_no_purchase_tax_in_collected_grid(self):
        company = self.company_data["company"]
        taxes = self.env["account.tax"].search(
            [("company_id", "=", company.id), ("type_tax_use", "=", "purchase")]
        )
        names = set(
            taxes.repartition_line_ids.tag_ids.mapped(lambda t: t.name.lstrip("+-"))
        )
        self.assertNotIn("tax.16%", names)

    def test_fix_existing_company(self):
        """A chart loaded before the module: the hook repairs the taxes."""
        company = self.company_data["company"]
        tax = self._tax("tax_18_purch_serv")
        collected = self.env["account.account.tag"].search(
            [
                ("name", "in", ("tax.16%", "+tax.16%")),
                ("applicability", "=", "taxes"),
                ("country_id", "=", self.env.ref("base.do").id),
            ],
            limit=1,
        )
        line = tax.repartition_line_ids.filtered(
            lambda l: l.repartition_type == "tax" and l.document_type == "invoice"
        )
        line.tag_ids = collected
        self.env["account.chart.template"]._l10n_do_fix_company_purchase_itbis_grids(
            company
        )
        self.assertEqual(
            {name.lstrip("+-") for name in line.tag_ids.mapped("name")},
            {"tax.paid.service"},
        )

    def test_spanish_names(self):
        self.env["res.lang"]._activate_lang("es_DO")
        self.env["account.chart.template"]._l10n_do_load_spanish()
        tax = self._tax("tax_0_purch").with_context(lang="es_DO")
        self.assertEqual(tax.name, "Exento ITBIS")
        self.assertEqual(tax.invoice_label, "Exento ITBIS Compras")
        account = (
            self.env["account.chart.template"]
            .with_company(self.company_data["company"])
            .ref("l10n_do_21010200")
            .with_context(lang="es_DO")
        )
        self.assertEqual(account.name, "Cuentas por Pagar a Proveedores Locales")
