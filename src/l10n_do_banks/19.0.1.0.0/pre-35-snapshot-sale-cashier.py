"""Freeze the v17 ``sale_pos_backend`` configuration before its tables disappear.

``sale_pos_backend`` (cash registers built on ``sale.order``) is replaced in 19.0
by the native Point of Sale. Its configuration is rebuilt as ``pos.config`` /
``pos.payment.method`` / ``pos.bill`` by ``end-35-migrate-sale-cashier-to-pos``,
but that script needs the ORM of ``point_of_sale`` while the legacy tables are
gone by then. This script bridges both moments:

  1. Copies the legacy tables to ``zz_legacy_*`` (Odoo ignores unknown tables,
     so they survive the upgrade). They are dropped by hand once the migration
     is validated.
  2. Keeps cash register / session traceability on invoices and payments as a
     read-only manual text field ``x_legacy_cashier``.
  3. Forces the install of ``point_of_sale``, and of ``pos_order_currency`` when a
     cash register used a journal or a pricelist in a foreign currency.

The sessions and the payment -> session links are also snapshotted for
``end-36-migrate-sale-cashier-sessions``; cash counts and journal controls are
kept only for consultation.

Nothing runs when ``point_of_sale`` is already installed: the database already
has its own registers and sessions, and without the snapshot the ``end-`` scripts
do nothing either.

Pending decision: keeping ``x_legacy_cashier`` is provisional; whether to keep
it, extend it or drop it must be discussed with the client.
"""

import logging

from odoo.upgrade import util

_logger = logging.getLogger(__name__)

_MODULE = "sale_pos_backend"
_CURRENCY_MODULE = "pos_order_currency"

# Legacy tables read by end-35 / end-36. The m2m names were checked against a
# real 17.0 database (``payment_id`` / ``refund_id`` are explicit relations).
# The cashbox detail and journal control tables have no 19.0 destination; they
# are kept only for consultation.
_TABLES = [
    "sale_cashier",
    "cashbox_template",
    "payment_id",
    "refund_id",
    "product_pricelist_sale_cashier_rel",
    "sale_cashier_stock_warehouse_rel",
    "cashbox_template_sale_cashier_rel",
    "sale_cashier_sale_return_reason_rel",
    "sale_return_reason",
    "sale_cashier_session",
    "sale_cashier_session_balance",
    "sale_cashier_session_cashbox_detail",
    "sale_cashier_journal_control",
    "sale_cashier_journal_statement",
]

_PAYMENT_SESSION_TABLE = "zz_legacy_payment_session"

_FIELD = "x_legacy_cashier"
_FIELD_LABEL = "Caja / sesión (v17)"
_TRACEABILITY_TABLES = {"account_move": "account.move", "account_payment": "account.payment"}


def migrate(cr, version):
    if not util.module_installed(cr, _MODULE):
        _logger.info("%s is not installed; nothing to snapshot.", _MODULE)
        return
    if util.module_installed(cr, "point_of_sale"):
        _logger.warning("point_of_sale is already installed; %s registers and sessions are NOT migrated.", _MODULE)
        return

    _snapshot_tables(cr)
    _snapshot_payment_sessions(cr)
    for table, model in _TRACEABILITY_TABLES.items():
        _keep_traceability(cr, table, model)

    util.force_install_module(cr, "point_of_sale")
    _logger.info("point_of_sale forced to install to rebuild the cash registers.")
    _install_order_currency(cr)


def _install_order_currency(cr):
    """Install the module that lets a register sell and collect in several currencies."""
    if not _has_foreign_currency(cr):
        return
    # Forcing a module that is not in the addons path aborts the whole upgrade.
    if _CURRENCY_MODULE not in util.get_modules():
        _logger.warning(
            "%s is not in the addons path; foreign journals and pricelists of the registers will NOT be migrated.",
            _CURRENCY_MODULE,
        )
        return
    util.force_install_module(cr, _CURRENCY_MODULE)
    _logger.info("%s forced to install: some cash registers use a foreign currency.", _CURRENCY_MODULE)


def _has_foreign_currency(cr):
    queries = {
        "payment_id": """
            SELECT 1
              FROM payment_id r
              JOIN account_journal j ON j.id = r.account_journal_id
              JOIN res_company c ON c.id = j.company_id
             WHERE j.currency_id != c.currency_id
             LIMIT 1
        """,
        "product_pricelist_sale_cashier_rel": """
            SELECT 1
              FROM product_pricelist_sale_cashier_rel r
              JOIN sale_cashier s ON s.id = r.sale_cashier_id
              JOIN product_pricelist l ON l.id = r.product_pricelist_id
              JOIN res_company c ON c.id = s.company_id
             WHERE l.currency_id != c.currency_id
             LIMIT 1
        """,
    }
    for table, query in queries.items():
        if util.table_exists(cr, table):
            cr.execute(query)
            if cr.rowcount:
                return True
    return False


def _snapshot_tables(cr):
    for table in _TABLES:
        target = f"zz_legacy_{table}"
        if not util.table_exists(cr, table):
            _logger.warning("Legacy table %s not found; skipped.", table)
            continue
        if util.table_exists(cr, target):
            _logger.info("%s already exists; keeping the first snapshot.", target)
            continue
        # Plain copy: the ORM cannot read tables of a module that is going away.
        cr.execute(util.format_query(cr, "CREATE TABLE {} AS SELECT * FROM {}", target, table))
        _logger.info("Snapshot %s -> %s (%d rows).", table, target, cr.rowcount)


def _snapshot_payment_sessions(cr):
    """Keep the payment -> v17 session link that end-36 writes as ``pos_session_id``.

    The upgrade platform drops ``account_payment.session_id`` (gone in the
    CECOMSA build), but the payment's own journal entry still carries it in
    ``account_move.session_id``. Payments whose entry has no session are left
    unlinked: their session is never guessed.
    """
    if util.table_exists(cr, _PAYMENT_SESSION_TABLE):
        _logger.info("%s already exists; keeping the first snapshot.", _PAYMENT_SESSION_TABLE)
        return
    if not util.column_exists(cr, "account_move", "session_id"):
        _logger.warning("account_move has no session column; payments will not be linked to sessions.")
        return
    source = "m.session_id"
    if util.column_exists(cr, "account_payment", "session_id"):
        source = "COALESCE(p.session_id, m.session_id)"
    cr.execute(
        util.format_query(
            cr,
            """
            CREATE TABLE {table} AS
            SELECT p.id AS payment_id, {source} AS session_id
              FROM account_payment p
              JOIN account_move m ON m.id = p.move_id
             WHERE {source} IS NOT NULL
            """,
            table=_PAYMENT_SESSION_TABLE,
            source=util.SQLStr(source),
        )
    )
    _logger.info("Snapshot payment -> session links -> %s (%d rows).", _PAYMENT_SESSION_TABLE, cr.rowcount)


def _keep_traceability(cr, table, model):
    if not (util.column_exists(cr, table, "cashier_id") and util.column_exists(cr, table, "session_id")):
        _logger.info("%s has no cashier/session columns; traceability skipped.", table)
        return

    util.create_column(cr, table, _FIELD, "varchar")
    _register_manual_field(cr, model)

    # Bulk UPDATE: ~400k invoices in the biggest client, too many for the ORM.
    cr.execute(
        util.format_query(
            cr,
            """
            UPDATE {table} t
               SET {field} = concat_ws(
                       ' / ',
                       (SELECT c.name FROM sale_cashier c WHERE c.id = t.cashier_id),
                       (SELECT s.name FROM sale_cashier_session s WHERE s.id = t.session_id)
                   )
             WHERE t.cashier_id IS NOT NULL
               AND t.{field} IS NULL
            """,
            table=table,
            field=_FIELD,
        )
    )
    _logger.info("Backfilled %s.%s for %d row(s).", table, _FIELD, cr.rowcount)


def _register_manual_field(cr, model):
    """Expose the column as a manual char field so it can be filtered from the UI."""
    # Same pattern as pre-20: manual fields need the `x_` prefix and a jsonb label.
    cr.execute(
        """
        INSERT INTO ir_model_fields
            (model_id, model, name, field_description, ttype,
             state, store, copied, readonly, required, "index", selectable)
        SELECT m.id, %(model)s, %(name)s,
               jsonb_build_object('en_US', %(label)s, 'es_DO', %(label)s),
               'char', 'manual', TRUE, FALSE, TRUE, FALSE, FALSE, TRUE
          FROM ir_model m
         WHERE m.model = %(model)s
           AND NOT EXISTS (
               SELECT 1 FROM ir_model_fields
                WHERE model = %(model)s AND name = %(name)s
           )
        """,
        {"model": model, "name": _FIELD, "label": _FIELD_LABEL},
    )
