"""The NCF ranges moved here from l10n_do_ecf_miramar (Miramar e-CF connector).

Databases that already have them keep their rows: the model, its fields, views, menu, cron, access and rule
change owner to this module before it loads, so they are updated in place instead of being created again
(and the table is never dropped when the connector stops declaring the model).
"""
import logging

_logger = logging.getLogger(__name__)

STAYS_IN_CONNECTOR = ("field_l10n_do_ncf_range__authorization_id",)


def migrate(cr, version):
    cr.execute(
        """
        UPDATE ir_model_data SET module = 'l10n_do_accounting'
        WHERE module = 'l10n_do_ecf_miramar'
          AND name LIKE %s
          AND name NOT IN %s
          AND NOT EXISTS (
              SELECT 1 FROM ir_model_data o WHERE o.module = 'l10n_do_accounting' AND o.name = ir_model_data.name)
        """,
        ("%ncf_range%", STAYS_IN_CONNECTOR),
    )
    if cr.rowcount:
        _logger.info("NCF ranges: %s records moved from l10n_do_ecf_miramar to l10n_do_accounting", cr.rowcount)
    # the connector loaded its cron as noupdate: take this module's name and schedule
    cr.execute(
        """
        UPDATE ir_model_data SET noupdate = FALSE
        WHERE module = 'l10n_do_accounting' AND model IN ('ir.cron', 'ir.actions.server') AND name LIKE %s
        """,
        ("%ncf_range%",),
    )
