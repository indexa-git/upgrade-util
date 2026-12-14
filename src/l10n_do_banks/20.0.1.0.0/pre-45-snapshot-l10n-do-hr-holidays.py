"""Keep which time off types count in calendar days before ``l10n_do_hr_holidays`` goes away.

In 20.0 ``hr.leave.type`` is merged into ``hr.work.entry.type``, which counts calendar days natively
(``count_days_as`` and ``include_public_holidays_in_duration``). The module is not ported. Its only data is the
``hr_leave_type.l10n_do_duration_type`` column, which the merge does not carry over. Once a type has requests,
20.0 refuses to change ``count_days_as`` from the UI, so the setting cannot be restored by hand.

This script runs before the merge (``l10n_do_banks`` has no dependencies and loads right after ``base``). It:

1. Copies every type with its duration basis to ``zz_legacy_l10n_do_hr_leave_type``.
2. Copies the requests and allocations of those types (``id`` -> old type) to
   ``zz_legacy_l10n_do_hr_leave_type_rel``. Their ids survive the upgrade, so ``end-45`` finds through them the
   work entry type each old type became.
3. Uninstalls ``l10n_do_hr_holidays``: its views extend views that are gone in 20.0. Uninstalling it drops its
   column, so this happens after the copy.

Plain SQL: the ORM of the old models is not loaded. The ``zz_legacy_*`` tables are dropped by hand once the
migration is checked.
"""

import logging

from odoo.upgrade import util

_logger = logging.getLogger(__name__)

_MODULE = "l10n_do_hr_holidays"
TYPES_TABLE = "zz_legacy_l10n_do_hr_leave_type"
REL_TABLE = "zz_legacy_l10n_do_hr_leave_type_rel"


def migrate(cr, version):
    if not util.module_installed(cr, _MODULE):
        return
    if util.table_exists(cr, TYPES_TABLE):
        _logger.info("%s already exists; keeping the first snapshot.", TYPES_TABLE)
    elif util.column_exists(cr, "hr_leave_type", "l10n_do_duration_type"):
        _snapshot(cr)
    else:
        _logger.error(
            "hr_leave_type.l10n_do_duration_type is already gone: the calendar day types of %s cannot be migrated "
            "and must be set again by hand (Count Days as: Calendar Days, Ignore Public Holidays).",
            _MODULE,
        )
    util.uninstall_module(cr, _MODULE)
    _logger.info("Uninstalled %s: counting in calendar days is native in 20.0.", _MODULE)


def _snapshot(cr):
    name = "t.name->>'en_US'" if util.column_type(cr, "hr_leave_type", "name") == "jsonb" else "t.name"
    cr.execute(
        util.format_query(
            cr,
            """
            CREATE TABLE {table} AS
            SELECT t.id AS leave_type_id,
                   {name} AS name,
                   t.l10n_do_duration_type = 'natural_day' AS calendar_days
              FROM hr_leave_type t
            """,
            table=TYPES_TABLE,
            name=util.SQLStr(name),
        )
    )
    cr.execute(util.format_query(cr, "SELECT count(*), count(*) FILTER (WHERE calendar_days) FROM {}", TYPES_TABLE))
    types, calendar_types = cr.fetchone()
    _logger.info("Snapshot %s: %d type(s), %d in calendar days.", TYPES_TABLE, types, calendar_types)
    if not calendar_types:
        return
    cr.execute(
        util.format_query(
            cr,
            """
            CREATE TABLE {table} AS
            SELECT 'hr.leave'::varchar AS res_model, id AS res_id, holiday_status_id AS leave_type_id
              FROM hr_leave
             WHERE holiday_status_id IS NOT NULL
             UNION ALL
            SELECT 'hr.leave.allocation', id, holiday_status_id
              FROM hr_leave_allocation
             WHERE holiday_status_id IS NOT NULL
            """,
            table=REL_TABLE,
        )
    )
    _logger.info("Snapshot %s: %d request(s) and allocation(s).", REL_TABLE, cr.rowcount)
