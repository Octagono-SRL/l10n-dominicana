from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Repair the purchase ITBIS grids of companies whose Dominican chart
    was loaded with the wrong ones (odoo/odoo#286563). Only tax lines still
    carrying the upstream value change; posted entries keep their grids."""
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    env["account.chart.template"]._l10n_do_fix_company_purchase_itbis_grids()
    env["account.chart.template"]._l10n_do_load_spanish()
