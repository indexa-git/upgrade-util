"""Retire ``l10n_do_hr_recurrent_news`` without losing its recurrences.

In 17.0 the module turned a validated ``l10n.do.hr.news`` into an
``hr.contract.news`` (amount per payslip, number of dues, payslip run days) and
linked both ways (``contract_news_id`` / ``l10n_do_hr_news_id``). From 19.0 on
there is no ``hr.contract.news``: ``l10n_do_hr_payroll`` converts those records
into ``hr.salary.attachment`` and drops the model, and ``l10n_do_hr_payroll_news``
creates the salary adjustment from the news itself (``duration_type``,
``payslip_input_amount``, ``payslip_total_amount``, ``l10n_do_apply_on``,
``salary_attachment_id``).

``l10n_do_banks`` has no dependency, so this runs before every HR module is
updated, while the 17.0 columns are still there. Uninstalling the module drops
every field it owns, so this script first:

  1. Snapshots each news that is recurrent or has a contract news into
     ``zz_legacy_recurrent_news`` (Odoo ignores unknown tables, so it survives
     the upgrade). ``end-37-recurrent-news-to-salary-adjustments`` reads it.
  2. Hands ``recurrent_amount`` and ``payment_quantity`` over to
     ``l10n_do_hr_news_accounts_receivable`` when it is installed: that module
     depended on this one in 17.0 and owns both fields from 19.0 on.
  3. Uninstalls the module.

The snapshot table is kept for consultation; drop it by hand once the migration
is validated.
"""

import logging

from odoo.upgrade import util

_logger = logging.getLogger(__name__)

_MODULE = "l10n_do_hr_recurrent_news"
_RECEIVABLE_MODULE = "l10n_do_hr_news_accounts_receivable"
_RECEIVABLE_FIELDS = ("recurrent_amount", "payment_quantity")
_SNAPSHOT = "zz_legacy_recurrent_news"


def _contract_employee_sql(cr):
    """SQL expression that resolves ``cn.contract_id`` to an employee."""
    for table in ("hr_contract", "hr_version"):
        if util.column_exists(cr, table, "employee_id"):
            return "(SELECT employee_id FROM %s WHERE id = cn.contract_id)" % table
    return "NULL::integer"


def _snapshot(cr):
    if util.table_exists(cr, _SNAPSHOT):
        _logger.info("%s already exists; keeping the previous snapshot.", _SNAPSHOT)
        return
    if not util.column_exists(cr, "l10n_do_hr_news", "is_recurrent_news_type"):
        _logger.warning("l10n_do_hr_news has no recurrent news columns; nothing to snapshot.")
        return
    has_contract_news = util.column_exists(cr, "hr_contract_news", "l10n_do_hr_news_id")

    cr.execute(
        """
        CREATE TABLE {snapshot} (
            news_id integer PRIMARY KEY,
            is_recurrent_news_type boolean,
            recurrent_amount numeric,
            payment_quantity integer,
            is_dues boolean,
            applies_specific_payslip_run boolean,
            start_date_day varchar,
            end_date_day varchar,
            contract_news_id integer,
            contract_news_name varchar,
            contract_news_amount numeric,
            contract_news_is_dues boolean,
            contract_news_dues integer,
            contract_news_dues_remaining integer,
            contract_news_is_active boolean,
            contract_news_applies_specific boolean,
            contract_news_start_date_day varchar,
            employee_id integer
        )
        """.format(snapshot=_SNAPSHOT)
    )
    if has_contract_news:
        cr.execute(
            """
            INSERT INTO {snapshot}
            SELECT DISTINCT ON (n.id)
                   n.id, n.is_recurrent_news_type, n.recurrent_amount, n.payment_quantity, n.is_dues,
                   n.applies_specific_payslip_run, n.start_date_day, n.end_date_day,
                   cn.id, cn.name, cn.amount, cn.is_dues, cn.dues, cn.dues_remaining, cn.is_active,
                   cn.applies_specific_payslip_run, cn.start_date_day,
                   COALESCE({employee}, n.employee_id)
              FROM l10n_do_hr_news n
              LEFT JOIN hr_contract_news cn
                ON cn.id = n.contract_news_id OR cn.l10n_do_hr_news_id = n.id
             WHERE n.is_recurrent_news_type OR cn.id IS NOT NULL
             ORDER BY n.id, (cn.id = n.contract_news_id) DESC NULLS LAST, cn.id
            """.format(snapshot=_SNAPSHOT, employee=_contract_employee_sql(cr))
        )
    else:
        cr.execute(
            """
            INSERT INTO {snapshot} (news_id, is_recurrent_news_type, recurrent_amount, payment_quantity, is_dues,
                                    applies_specific_payslip_run, start_date_day, end_date_day, employee_id)
            SELECT id, is_recurrent_news_type, recurrent_amount, payment_quantity, is_dues,
                   applies_specific_payslip_run, start_date_day, end_date_day, employee_id
              FROM l10n_do_hr_news
             WHERE is_recurrent_news_type
            """.format(snapshot=_SNAPSHOT)
        )
    _logger.info("Snapshotted %d recurrent news into %s.", cr.rowcount, _SNAPSHOT)


def _keep_receivable_fields(cr):
    if not util.module_installed(cr, _RECEIVABLE_MODULE):
        return
    for fname in _RECEIVABLE_FIELDS:
        util.move_field_to_module(cr, "l10n.do.hr.news", fname, _MODULE, _RECEIVABLE_MODULE, skip_inherit="*")
    _logger.info("Moved %s to %s.", ", ".join(_RECEIVABLE_FIELDS), _RECEIVABLE_MODULE)


def migrate(cr, version):
    if not util.module_installed(cr, _MODULE):
        _logger.debug("%s is not installed; skipping.", _MODULE)
        return
    _snapshot(cr)
    _keep_receivable_fields(cr)
    util.uninstall_module(cr, _MODULE)
    _logger.info("Uninstalled %s.", _MODULE)
