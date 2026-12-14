"""Count in calendar days the work entry types that ``l10n_do_hr_holidays`` counted in calendar days.

Reads the snapshot of ``pre-45-snapshot-l10n-do-hr-holidays`` and sets ``count_days_as = 'calendar'`` and
``include_public_holidays_in_duration = TRUE`` (the module counted weekends and public holidays alike).

Each old ``hr.leave.type`` is matched to the ``hr.work.entry.type`` it became:

1. through its requests and allocations, whose ids survive the upgrade;
2. otherwise, through a single active work entry type with the same English name.

A work entry type that also took requests of a type counted in working days is left as it is and logged. Types
that cannot be matched are logged too; they have no requests, so they can be set from the UI.

SQL: the setting is written directly because 20.0 forbids changing it from the ORM once a type has requests.
Existing requests keep the number of days already stored.
"""

import logging

from odoo.upgrade import util

_logger = logging.getLogger(__name__)

TYPES_TABLE = "zz_legacy_l10n_do_hr_leave_type"
REL_TABLE = "zz_legacy_l10n_do_hr_leave_type_rel"


def migrate(cr, version):
    if not util.table_exists(cr, TYPES_TABLE):
        return
    if not util.column_exists(cr, "hr_work_entry_type", "count_days_as"):
        _logger.error("hr_work_entry_type has no count_days_as column: the calendar day types are not migrated.")
        return
    cr.execute(util.format_query(cr, "SELECT 1 FROM {} WHERE calendar_days LIMIT 1", TYPES_TABLE))
    if not cr.rowcount:
        return

    links = _links(cr)
    calendar = {}
    working = set()
    for leave_type_id, name, calendar_days, work_entry_type_ids in links:
        for work_entry_type_id in work_entry_type_ids:
            if calendar_days:
                calendar.setdefault(work_entry_type_id, []).append(name)
            else:
                working.add(work_entry_type_id)
        if calendar_days and not work_entry_type_ids:
            _logger.warning(
                "Time off type %r (id %s, counted in calendar days) has no matching work entry type: "
                "set 'Count Days as: Calendar Days' and 'Ignore Public Holidays' by hand if it still exists.",
                name,
                leave_type_id,
            )

    for work_entry_type_id in sorted(calendar.keys() & working):
        _logger.warning(
            "Work entry type %s took types counted in calendar days (%s) and in working days: left in working days.",
            work_entry_type_id,
            ", ".join(calendar.pop(work_entry_type_id)),
        )
    if not calendar:
        return

    cr.execute(
        """
        UPDATE hr_work_entry_type
           SET count_days_as = 'calendar',
               include_public_holidays_in_duration = TRUE
         WHERE id = ANY(%s)
     RETURNING id
        """,
        [sorted(calendar)],
    )
    for (work_entry_type_id,) in cr.fetchall():
        _logger.info(
            "Work entry type %s now counts calendar days (from %s).",
            work_entry_type_id,
            ", ".join(calendar[work_entry_type_id]),
        )


def _links(cr):
    """Return ``(leave_type_id, name, calendar_days, [work_entry_type_id, ...])`` for every old type."""
    record_links = "SELECT NULL::int AS leave_type_id, NULL::int AS work_entry_type_id WHERE FALSE"
    if util.table_exists(cr, REL_TABLE):
        record_links = util.format_query(
            cr,
            """
            SELECT r.leave_type_id, l.work_entry_type_id
              FROM {rel} r
              JOIN hr_leave l ON r.res_model = 'hr.leave' AND l.id = r.res_id
             WHERE l.work_entry_type_id IS NOT NULL
             UNION
            SELECT r.leave_type_id, a.work_entry_type_id
              FROM {rel} r
              JOIN hr_leave_allocation a ON r.res_model = 'hr.leave.allocation' AND a.id = r.res_id
             WHERE a.work_entry_type_id IS NOT NULL
            """,
            rel=REL_TABLE,
        )
    cr.execute(
        util.format_query(
            cr,
            """
            WITH by_records AS ({record_links}),
                 by_name AS (
                    SELECT t.leave_type_id, min(w.id) AS work_entry_type_id
                      FROM {types} t
                      JOIN hr_work_entry_type w ON w.name->>'en_US' = t.name AND w.active
                     WHERE NOT EXISTS (SELECT 1 FROM by_records b WHERE b.leave_type_id = t.leave_type_id)
                  GROUP BY t.leave_type_id
                    HAVING count(*) = 1
                 ),
                 matches AS (
                    SELECT * FROM by_records
                     UNION
                    SELECT * FROM by_name
                 )
            SELECT t.leave_type_id, t.name, t.calendar_days,
                   COALESCE(array_agg(m.work_entry_type_id ORDER BY m.work_entry_type_id)
                            FILTER (WHERE m.work_entry_type_id IS NOT NULL), '{{}}')
              FROM {types} t
         LEFT JOIN matches m ON m.leave_type_id = t.leave_type_id
          GROUP BY t.leave_type_id, t.name, t.calendar_days
          ORDER BY t.leave_type_id
            """,
            record_links=util.SQLStr(record_links),
            types=TYPES_TABLE,
        )
    )
    return cr.fetchall()
