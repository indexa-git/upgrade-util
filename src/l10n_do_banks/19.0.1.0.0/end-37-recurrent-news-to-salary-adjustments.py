"""Carry the 17.0 recurrent news over to the ``l10n_do_hr_payroll_news`` fields.

Reads ``zz_legacy_recurrent_news`` (``pre-24-snapshot-and-uninstall-recurrent-news``)
once every module is updated. By then ``l10n_do_hr_payroll`` has turned each
``hr.contract.news`` into an ``hr.salary.attachment`` (description = the
contract news name, same employee) and dropped the model. For each news this
script:

  * sets ``duration_type``, ``payslip_input_amount``, ``payslip_total_amount``
    and ``l10n_do_apply_on`` with the same rules ``l10n_do_hr_payroll`` uses for
    the adjustment: dues -> limited (amount x dues), otherwise unlimited; a
    specific payslip run starting on day 15 or earlier -> first payslip, later
    -> second payslip;
  * links ``salary_attachment_id`` to that adjustment when the news has none.

Only SQL is used and the columns are checked, so it works on the 19.0 and the
20.0 shape of ``hr.salary.attachment``. Re-running is safe. News whose
adjustment cannot be found are logged by id.
"""

import logging

from odoo.upgrade import util

_logger = logging.getLogger(__name__)

_SNAPSHOT = "zz_legacy_recurrent_news"
_NEWS_COLUMNS = ("duration_type", "payslip_input_amount", "payslip_total_amount", "l10n_do_apply_on")


def _values(row):
    """Return (duration_type, amount per payslip, total amount, apply on) of a snapshot row."""
    if row["contract_news_id"]:
        amount = row["contract_news_amount"]
        is_dues, dues = row["contract_news_is_dues"], row["contract_news_dues"]
        specific, start_day = row["contract_news_applies_specific"], row["contract_news_start_date_day"]
    else:
        amount = row["recurrent_amount"]
        is_dues, dues = row["is_dues"], row["payment_quantity"]
        specific, start_day = row["applies_specific_payslip_run"], row["start_date_day"]
    amount = float(amount or 0.0)
    if is_dues and dues and dues > 0:
        duration_type, total = "limited", amount * dues
    else:
        duration_type, total = "unlimited", 0.0
    apply_on = ("first" if int(start_day or 1) <= 15 else "second") if specific else "all"
    return duration_type, amount, total, apply_on


def _attachment_query(cr):
    """Query that finds the adjustment built from a contract news, or None."""
    if not util.table_exists(cr, "hr_salary_attachment"):
        return None
    if util.column_exists(cr, "hr_salary_attachment", "employee_id"):
        employee_match = "a.employee_id = %(employee_id)s"
    elif util.table_exists(cr, "hr_employee_hr_salary_attachment_rel"):
        employee_match = """EXISTS (SELECT 1 FROM hr_employee_hr_salary_attachment_rel r
                                    WHERE r.hr_salary_attachment_id = a.id
                                      AND r.hr_employee_id = %(employee_id)s)"""
    else:
        return None
    return """
        SELECT a.id
          FROM hr_salary_attachment a
         WHERE a.description = %(name)s
           AND {employee_match}
           AND NOT EXISTS (SELECT 1 FROM l10n_do_hr_news n
                            WHERE n.salary_attachment_id = a.id AND n.id != %(news_id)s)
         ORDER BY a.id
         LIMIT 1
    """.format(employee_match=employee_match)


def migrate(cr, version):
    if not util.table_exists(cr, _SNAPSHOT):
        return
    missing = [c for c in (*_NEWS_COLUMNS, "salary_attachment_id") if not util.column_exists(cr, "l10n_do_hr_news", c)]
    if missing:
        _logger.warning(
            "l10n_do_hr_news lacks %s (is l10n_do_hr_payroll_news installed?); %s is left untouched.",
            ", ".join(missing),
            _SNAPSHOT,
        )
        return

    attachment_query = _attachment_query(cr)
    cr.execute("SELECT * FROM {} ORDER BY news_id".format(_SNAPSHOT))
    rows = cr.dictfetchall()
    linked, unmatched = 0, []
    for row in rows:
        duration_type, amount, total, apply_on = _values(row)
        attachment_id = None
        if row["contract_news_id"] and attachment_query and row["employee_id"]:
            cr.execute(
                attachment_query,
                {"name": row["contract_news_name"], "employee_id": row["employee_id"], "news_id": row["news_id"]},
            )
            found = cr.fetchone()
            attachment_id = found and found[0]
            if not attachment_id:
                unmatched.append(row["news_id"])
        cr.execute(
            """
            UPDATE l10n_do_hr_news
               SET duration_type = %s,
                   payslip_input_amount = %s,
                   payslip_total_amount = %s,
                   l10n_do_apply_on = %s,
                   salary_attachment_id = COALESCE(salary_attachment_id, %s)
             WHERE id = %s
            """,
            [duration_type, amount, total, apply_on, attachment_id, row["news_id"]],
        )
        linked += bool(attachment_id)

    util.env(cr)["l10n.do.hr.news"].invalidate_model()
    _logger.info(
        "Recurrent news migrated: %d news updated, %d linked to their salary adjustment.",
        len(rows),
        linked,
    )
    if unmatched:
        _logger.warning(
            "Recurrent news %s had a contract news but no matching salary adjustment was found.",
            ", ".join(map(str, unmatched)),
        )
