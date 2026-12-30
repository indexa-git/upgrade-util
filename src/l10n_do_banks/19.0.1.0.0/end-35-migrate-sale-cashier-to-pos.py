"""Rebuild the v17 ``sale_pos_backend`` cash registers as native Point of Sale.

Reads the ``zz_legacy_*`` snapshot taken by ``pre-35-snapshot-sale-cashier`` and
creates, in this order (each step references the previous ones):

    cashbox.template  -> pos.bill            (one per value and currency)
    payment journals  -> pos.payment.method  (one per journal)
    sale.cashier      -> pos.config

Everything that has no native destination is logged as a warning per cash
register, so the report of what the client loses comes from its own data.
Re-running is safe: registers already migrated are skipped.

Foreign-currency journals, pricelists and bills are migrated when
``pos_order_currency`` is installed (see pre-35) and skipped otherwise. That
module needs the main cash drawer, the first cash method, in the company
currency: a register without one gets no foreign cash. A register that fails
with its foreign currencies is migrated again without them.

Pending decision (the script only reports it): a cash journal shared by several
registers is assigned to the first one only (active first, then lowest id),
because native POS forbids one cash method in several registers. The client
creates the missing journals. Some of the shared ones are not real cash
(withholdings, exchange difference) and must be reviewed one by one.
"""

import logging

from odoo import Command
from odoo.tools import mute_logger

from odoo.upgrade import util

_logger = logging.getLogger(__name__)

# Denominations outside this range are opening balances typed as "coins" in v17.
_BILL_MIN = 0.01
_BILL_MAX = 2000.0

# sale.cashier fields with no pos.config equivalent, reported when set.
_LOST_FIELDS = [
    "session_user_id",
    "default_partner_id",
    "account_analytic_id",
    "team_id",
    "operating_unit_id",
    "auto_confirm_picking",
    "delivered_quantities",
    "auto_confirm_return_picking",
    "multi_journal_payment",
    "cash_back",
    "auto_cash_back_modal",
    "can_edit_price_list",
    "can_edit_payment_date",
    "can_edit_memo",
    "payment_authorization_code",
    "account_show_rate",
    "cashier_lots_serials",
    "reason_return_required",
    "journal_control",
    "journal_amount_authorized_diff",
    "specific_credit_note",
    "partial_payments_with_card_bin",
    "l10n_do_receipt_show_lot",
    "cash_control_multi_currency",
    "payment_journal_id",
    "can_use_external_order",
    "can_use_external_moves",
    "cashier_user_id",
    "is_sale_pos_backend_sales_person",
    "link_sales_person",
    "can_return_external_orders",
]

_MAP_TABLE = "zz_legacy_cashier_pos_config_map"

# Order of the cash methods. All of them need one: a method without sequence goes last.
_SEQUENCE_MAIN_CASH = 10
_SEQUENCE_CASH = 20
_SEQUENCE_FOREIGN_CASH = 100

# Integrator accounts that must never be picked as the PoS manager.
_EXCLUDED_LOGINS = ("iterativo-admin",)


def migrate(cr, version):
    if not util.table_exists(cr, "zz_legacy_sale_cashier"):
        _logger.info("No sale_cashier snapshot (see pre-35); nothing to migrate.")
        return
    env = util.env(cr)
    if "pos.config" not in env:
        _logger.error("point_of_sale is not installed; cash registers cannot be migrated.")
        return

    cr.execute(
        util.format_query(
            cr, "CREATE TABLE IF NOT EXISTS {} (cashier_id int PRIMARY KEY, pos_config_id int)", _MAP_TABLE
        )
    )
    env["stock.warehouse"]._create_missing_pos_picking_types()

    cashiers = _fetch(cr, "SELECT * FROM zz_legacy_sale_cashier ORDER BY active DESC, id")
    cr.execute(util.format_query(cr, "SELECT cashier_id FROM {}", _MAP_TABLE))
    done = {row[0] for row in cr.fetchall()}
    pending = [c for c in cashiers if c["id"] not in done]
    if not pending:
        _logger.info("All %d cash registers already migrated.", len(cashiers))
        return

    if not done:
        _keep_loyalty_out_of_pos(cr, env)
    _ensure_pos_manager_employee(env, {c["company_id"] for c in pending})
    multi_currency = "order_currency_ids" in env["pos.config"]._fields
    bills = _migrate_bills(cr, env, multi_currency)
    methods = _PaymentMethods(env)
    failed = []
    for cashier in pending:
        migrated = _try_cashier(cr, env, cashier, bills, methods, multi_currency)
        if not migrated and multi_currency:
            _logger.warning("Cash register '%s': trying again without foreign currencies.", cashier["name"])
            migrated = _try_cashier(cr, env, cashier, bills, methods, False)
        if not migrated:
            failed.append(cashier["name"])

    _report_missing_rates(env)
    _report_refund_reasons(cr)
    _logger.info("Migrated %d cash register(s) to pos.config.", len(pending) - len(failed))
    if failed:
        _logger.warning("%d cash register(s) failed and must be created by hand: %s", len(failed), ", ".join(failed))


def _try_cashier(cr, env, cashier, bills, methods, multi_currency):
    """Migrate one register; return whether it was created.

    One broken register must not abort the whole upgrade; failures are warnings
    (with traceback) so they do not mark the upgrade as failed.
    """
    try:
        with util.savepoint(cr), mute_logger("odoo.sql_db"):
            _migrate_cashier(cr, env, cashier, bills, methods, multi_currency)
    except Exception:
        _logger.warning(
            "Cash register '%s' (sale.cashier %d) NOT migrated.", cashier["name"], cashier["id"], exc_info=True
        )
        env.invalidate_all(flush=False)
        methods.release(cashier)
        return False
    return True


def _keep_loyalty_out_of_pos(cr, env):
    """Keep the existing loyalty programs out of the new registers, as in v17.

    ``pos_loyalty`` is auto-installed with ``point_of_sale`` and its ``pos_ok``
    column defaults to True, so every sales/website program would apply to all
    registers and block session opening when its reward products are not
    available in PoS.
    """
    if not util.column_exists(cr, "loyalty_program", "pos_ok"):
        return
    # Plain SQL: a flag reset on every program, nothing to recompute.
    cr.execute("UPDATE loyalty_program SET pos_ok = false WHERE pos_ok")
    count = cr.rowcount
    if util.table_exists(cr, "loyalty_program_pos_config_rel"):
        cr.execute("DELETE FROM loyalty_program_pos_config_rel")
    # Flush: the operation types just given to the warehouses are still pending.
    env.invalidate_all()
    if count:
        _logger.warning(
            "%d loyalty program(s) taken out of Point of Sale (they never ran in v17 registers);"
            " enable them per register if needed.",
            count,
        )


def _ensure_pos_manager_employee(env, company_ids):
    """Give each company a PoS Administrator linked to an active employee.

    ``pos_hr`` (auto-installed) runs on every ``pos.config`` write: when no user
    explicitly in the PoS Administrator group has an employee in the register's
    company, it creates one for the first of them. That breaks when the user's
    only employee is archived (unique user/company), and every register fails.
    The lowest-id Settings administrator with an active employee in the company
    gets the group. When none has one, the lowest-id administrator with an active
    employee elsewhere gets a new active one there (archiving it would bring the
    problem back on the next register write).
    """
    if "advanced_employee_ids" not in env["pos.config"]._fields:
        return
    manager_group = env.ref("point_of_sale.group_pos_manager")
    admin_group = env.ref("base.group_system")
    Employee = env["hr.employee"].sudo()
    # Never default to the integrator's own admin account.
    excluded = env["res.users"].with_context(active_test=False).search([("login", "in", _EXCLUDED_LOGINS)])
    excluded |= env.ref("base.user_admin", raise_if_not_found=False) or excluded.browse()
    admin_domain = [
        ("user_id", "not in", excluded.ids),
        ("user_id.active", "=", True),
        ("user_id.share", "=", False),
        ("user_id.all_group_ids", "in", admin_group.id),
    ]
    for company in env["res.company"].browse(sorted(company_ids)):
        # Same lookup as pos_hr: explicit group members with access to the company.
        managers = manager_group.user_ids.filtered(lambda user, company=company: company in user.company_ids)
        if Employee.search_count([("user_id", "in", managers.ids), ("company_id", "=", company.id)], limit=1):
            continue
        in_company = [*admin_domain, ("user_id.company_ids", "in", company.id)]
        user = Employee.search([*in_company, ("company_id", "=", company.id)]).user_id.sorted("id")[:1]
        if not user:
            user = _create_company_employee(env, company, Employee.search(in_company).user_id.sorted("id"))
        if not user:
            _logger.warning(
                "Company '%s' has no administrator to link to an employee; pos_hr will try to create one"
                " and its registers may fail.",
                company.name,
            )
            continue
        if user in manager_group.user_ids:
            continue
        user.group_ids = [Command.link(manager_group.id)]
        _logger.warning(
            "User '%s' (id %d) added to PoS Administrator for company '%s': pos_hr needs a manager"
            " with an active employee to create the registers.",
            user.name,
            user.id,
            company.name,
        )


def _create_company_employee(env, company, candidates):
    """Create an active employee in ``company`` for the first of ``candidates``.

    Users with an employee there, even archived, are skipped: a second one breaks
    the unique user/company constraint.
    """
    taken = (
        env["hr.employee"]
        .sudo()
        .with_context(active_test=False)
        .search([("company_id", "=", company.id), ("user_id", "in", candidates.ids)])
        .user_id
    )
    user = (candidates - taken)[:1]
    if not user:
        return user
    try:
        with util.savepoint(env.cr):
            user.with_company(company).action_create_employee()
    except Exception:
        _logger.warning("Could not create an employee for '%s' in '%s'.", user.name, company.name, exc_info=True)
        env.invalidate_all(flush=False)
        return user.browse()
    _logger.warning("Employee created for '%s' (id %d) in company '%s'.", user.name, user.id, company.name)
    return user


def _fetch(cr, query, params=None):
    cr.execute(query, params)
    return cr.dictfetchall()


def _rel(cr, table, src, dst, src_id):
    """Ids linked to ``src_id`` in a snapshot m2m table (empty if not snapshotted)."""
    table = f"zz_legacy_{table}"
    if not util.table_exists(cr, table):
        return []
    cr.execute(util.format_query(cr, "SELECT {} FROM {} WHERE {} = %s ORDER BY 1", dst, table, src), [src_id])
    return [row[0] for row in cr.fetchall()]


def _migrate_bills(cr, env, multi_currency):
    """Return ``{cashbox_template_id: (pos.bill id, foreign currency id or False)}`` for values in range."""
    if not util.table_exists(cr, "zz_legacy_cashbox_template"):
        return {}
    rows = _fetch(
        cr,
        """
        SELECT t.id, t.value, t.currency_id = c.currency_id AS company_currency,
               t.currency_id, cur.name AS currency_name
          FROM zz_legacy_cashbox_template t
          JOIN res_company c ON c.id = t.company_id
          LEFT JOIN res_currency cur ON cur.id = t.currency_id
         WHERE t.sale_session_id IS NULL
        """,
    )
    Bill = env["pos.bill"]
    # The same value exists in several currencies; no currency means the one of the register.
    by_value = {(multi_currency and b.currency_id.id, b.value): b.id for b in Bill.search([])}
    mapping, foreign, out_of_range = {}, [], []
    for row in rows:
        value = row["value"]
        currency_id = False if row["company_currency"] else row["currency_id"]
        if not row["company_currency"] and not (multi_currency and currency_id):
            foreign.append(value)
            continue
        if not (_BILL_MIN <= value <= _BILL_MAX):
            out_of_range.append(value)
            continue
        key = (currency_id, value)
        if key not in by_value:
            vals = {"name": f"{value:.2f}", "value": value}
            if currency_id:
                vals.update({"name": f"{row['currency_name']} {value:.2f}", "currency_id": currency_id})
            by_value[key] = Bill.create(vals).id
        mapping[row["id"]] = (by_value[key], currency_id)
    if foreign:
        _logger.warning(
            "%d foreign-currency denomination(s) not migrated (pos_order_currency is not installed): %s",
            len(foreign),
            sorted(set(foreign)),
        )
    if out_of_range:
        _logger.warning(
            "%d denomination(s) out of %s-%s not migrated (opening balances, not coins): %s",
            len(out_of_range),
            _BILL_MIN,
            _BILL_MAX,
            sorted(set(out_of_range)),
        )
    return mapping


class _PaymentMethods:
    """Find-or-create one pos.payment.method per journal, tracking cash ownership."""

    def __init__(self, env):
        self.env = env
        self.cash_owner = {}

    def get(self, journal, cashier, multi_currency):
        """Return the method for ``journal``, or a reason why it cannot be used."""
        if journal.type not in ("cash", "bank"):
            return None, f"journal type {journal.type}"
        if _is_foreign(journal) and not multi_currency:
            return None, f"foreign currency {journal.currency_id.name}"
        if journal.type == "cash":
            owner = self.cash_owner.setdefault(journal.id, cashier)
            if owner["id"] != cashier["id"]:
                return None, f"cash journal already used by '{owner['name']}'"
        Method = self.env["pos.payment.method"].with_company(journal.company_id).with_context(active_test=False)
        method = Method.search([("journal_id", "=", journal.id)], limit=1)
        if not method:
            method = Method.create(
                {"name": journal.name, "journal_id": journal.id, "company_id": journal.company_id.id}
            )
        return method, None

    def release(self, cashier):
        """Free the cash journals claimed by a register whose migration failed."""
        for journal_id, owner in list(self.cash_owner.items()):
            if owner["id"] == cashier["id"]:
                del self.cash_owner[journal_id]


def _is_foreign(journal):
    return bool(journal.currency_id) and journal.currency_id != journal.company_id.currency_id


def _migrate_methods(cr, env, cashier, methods, issues, multi_currency):
    """Return the payment methods of a register, with its cash drawers in order."""
    payment_methods = env["pos.payment.method"]
    journal_ids = _rel(cr, "payment_id", "sale_cashier_id", "account_journal_id", cashier["id"])
    journals = env["account.journal"].browse(journal_ids).exists()
    shared_ids = _shared_journal_ids(cr)
    # Company currency first: whether it has cash decides if the foreign one can be used.
    for journal in journals.sorted(_is_foreign):
        if journal.company_id.id != cashier["company_id"]:
            issues.append(f"payment journal '{journal.name}' belongs to another company")
            continue
        is_foreign_cash = journal.type == "cash" and _is_foreign(journal)
        if is_foreign_cash and multi_currency and not payment_methods.filtered("is_cash_count"):
            issues.append(f"payment journal '{journal.name}' skipped: the register has no cash in the company currency")
            continue
        method, reason = methods.get(journal, cashier, multi_currency)
        if method:
            payment_methods |= method
        else:
            issues.append(f"payment journal '{journal.name}' skipped: {reason}")
    if not payment_methods:
        issues.append("NO payment method migrated: the register cannot take payments until one is set")
    if not payment_methods.journal_id.filtered(_is_foreign):
        return payment_methods

    # The first cash method is the main drawer, the one that gives the change.
    cash = payment_methods.filtered("is_cash_count")
    company_cash = cash.filtered(lambda method: not _is_foreign(method.journal_id))
    main_cash = (
        company_cash.filtered(lambda method: method.journal_id.id == cashier.get("payment_journal_id"))
        or company_cash.filtered(lambda method: method.journal_id.id not in shared_ids)
        or company_cash
    )[:1]
    for method in cash:
        if method == main_cash:
            method.sequence = _SEQUENCE_MAIN_CASH
        elif method in company_cash:
            method.sequence = _SEQUENCE_CASH
        else:
            method.sequence = _SEQUENCE_FOREIGN_CASH
    if main_cash:
        others = ", ".join((cash - main_cash).mapped("name"))
        issues.append(f"main cash drawer to review: '{main_cash.name}'; also counted at closing: {others or 'none'}")
    return payment_methods


def _shared_journal_ids(cr):
    """Payment journals used by more than one register."""
    if not util.table_exists(cr, "zz_legacy_payment_id"):
        return set()
    cr.execute(
        "SELECT account_journal_id FROM zz_legacy_payment_id GROUP BY account_journal_id"
        " HAVING count(DISTINCT sale_cashier_id) > 1"
    )
    return {row[0] for row in cr.fetchall()}


def _migrate_cashier(cr, env, cashier, bills, methods, multi_currency):
    name = cashier["name"]
    company = env["res.company"].browse(cashier["company_id"])
    issues = []

    payment_methods = _migrate_methods(cr, env, cashier, methods, issues, multi_currency)

    currency = company.currency_id
    pricelist_ids = _rel(
        cr, "product_pricelist_sale_cashier_rel", "sale_cashier_id", "product_pricelist_id", cashier["id"]
    )
    pricelists = env["product.pricelist"].browse(pricelist_ids).exists()
    default_pricelist = env["product.pricelist"].browse(cashier["pricelist_id"]).exists()
    if not multi_currency:
        foreign = pricelists.filtered(lambda p: p.currency_id != currency)
        if foreign:
            issues.append(f"pricelists skipped (foreign currency): {', '.join(foreign.mapped('name'))}")
        pricelists -= foreign
        if default_pricelist.currency_id != currency:
            default_pricelist = env["product.pricelist"]
    pricelists |= default_pricelist
    fallback_pricelist = pricelists.filtered(lambda p: p.currency_id == currency)[:1] or pricelists[:1]
    order_currencies = (payment_methods.journal_id.currency_id | pricelists.currency_id) - currency
    if order_currencies and pricelists.currency_id <= currency:
        names = ", ".join(order_currencies.mapped("name"))
        issues.append(f"it can collect in {names} but not sell in it: no pricelist in that currency")

    templates = _rel(cr, "cashbox_template_sale_cashier_rel", "sale_cashier_id", "cashbox_template_id", cashier["id"])
    bill_ids = {
        bill_id
        for bill_id, currency_id in (bills[t] for t in templates if t in bills)
        if not currency_id or currency_id in order_currencies.ids
    }
    vals = {
        "name": name,
        "active": cashier["active"],
        "company_id": company.id,
        "journal_id": env["account.journal"].with_company(company)._ensure_company_account_journal().id,
        "payment_method_ids": [Command.set(payment_methods.ids)],
        "use_pricelist": bool(pricelists),
        "pricelist_id": (default_pricelist or fallback_pricelist).id,
        "available_pricelist_ids": [Command.set(pricelists.ids)],
        "set_maximum_difference": bool(cashier["amount_authorized_diff"]),
        "amount_authorized_diff": cashier["amount_authorized_diff"] or 0.0,
        "module_pos_hr": bool(cashier.get("use_generic_users")),
        "default_bill_ids": [Command.set(sorted(bill_ids))],
    }
    if order_currencies:
        vals["order_currency_ids"] = [Command.set(order_currencies.ids)]

    invoice_journal = env["account.journal"].browse(cashier["journal_id"]).exists()
    if invoice_journal.type == "sale" and invoice_journal.company_id == company:
        vals["invoice_journal_id"] = invoice_journal.id
    else:
        issues.append("invoice journal not migrated (missing, not a sale journal or another company)")

    picking_type = _picking_type(cr, env, cashier, issues)
    if picking_type:
        vals["picking_type_id"] = picking_type.id

    config = env["pos.config"].with_company(company).create(vals)
    cr.execute(util.format_query(cr, "INSERT INTO {} VALUES (%s, %s)", _MAP_TABLE), [cashier["id"], config.id])

    issues += _lost_fields(cr, cashier, payment_methods)
    if issues:
        _logger.warning("Cash register '%s' -> pos.config %d:\n  - %s", name, config.id, "\n  - ".join(issues))
    else:
        _logger.info("Cash register '%s' -> pos.config %d.", name, config.id)


def _picking_type(cr, env, cashier, issues):
    warehouse_ids = _rel(cr, "sale_cashier_stock_warehouse_rel", "sale_cashier_id", "stock_warehouse_id", cashier["id"])
    warehouse_id = cashier.get("warehouse_id") or (warehouse_ids and warehouse_ids[0])
    others = [w for w in warehouse_ids if w != warehouse_id]
    if others:
        names = env["stock.warehouse"].browse(others).exists().mapped("name")
        issues.append(f"extra warehouses not migrated (one per register): {', '.join(names)}")
    warehouse = env["stock.warehouse"].browse(warehouse_id).exists() if warehouse_id else None
    if not warehouse or not warehouse.pos_type_id:
        issues.append("no warehouse with a PoS operation type; the default one was used")
        return None
    return warehouse.pos_type_id


def _lost_fields(cr, cashier, payment_methods):
    main_cash = payment_methods.filtered(lambda method: method.sequence == _SEQUENCE_MAIN_CASH)
    lost = []
    for field in _LOST_FIELDS:
        value = cashier.get(field)
        if field == "payment_journal_id" and value in main_cash.journal_id.ids:
            continue
        if value not in (None, False, "", 0, 0.0):
            lost.append(field if value is True else f"{field}={value}")
    issues = [f"no native equivalent: {', '.join(lost)}"] if lost else []
    refund_journals = _rel(cr, "refund_id", "sale_cashier_id", "account_journal_id", cashier["id"])
    if refund_journals:
        issues.append(f"refund journals not migrated: {len(refund_journals)}")
    reasons = _rel(cr, "sale_cashier_sale_return_reason_rel", "sale_cashier_id", "sale_return_reason_id", cashier["id"])
    if reasons:
        issues.append(f"return reasons not migrated: {len(reasons)}")
    return issues


def _report_missing_rates(env):
    """A register does not open while one of its additional currencies has no rate."""
    if "order_currency_ids" not in env["pos.config"]._fields:
        return
    configs = env["pos.config"].with_context(active_test=False).search([("order_currency_ids", "!=", False)])
    for company, company_configs in configs.grouped("company_id").items():
        for currency in company_configs.order_currency_ids:
            domain = [("currency_id", "=", currency.id), ("company_id", "in", (False, company.root_id.id))]
            if not env["res.currency.rate"].search_count(domain, limit=1):
                _logger.warning(
                    "Company '%s' has no %s rate: its registers with that currency will not open until one is set.",
                    company.name,
                    currency.name,
                )


def _report_refund_reasons(cr):
    if util.table_exists(cr, "zz_legacy_sale_return_reason"):
        cr.execute("SELECT count(*) FROM zz_legacy_sale_return_reason")
        _logger.warning("%d return reason(s) have no native equivalent and were not migrated.", cr.fetchone()[0])
