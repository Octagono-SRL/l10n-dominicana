from . import models
from . import wizard


def post_init_hook(env):
    env["account.chart.template"]._l10n_do_fix_company_purchase_itbis_grids()
    env["account.chart.template"]._l10n_do_load_spanish()
