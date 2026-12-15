import logging

from odoo.addons.base.maintenance.migrations import util

_logger = logging.getLogger(__name__)

_COMPENSATION_COLUMNS = [
    ("res_company", "compensation_currency_date_reference", "VARCHAR", "'invoice_date'"),
    ("res_company", "compensation_default_percentage_sale_base", "NUMERIC", "1"),
    ("res_company", "compensation_default_profit_percentage_sale_base", "NUMERIC", "1"),
]
MODULE_TO_INSTALL = "user_default_iot_printer"


def ensure_compensation_columns(cr):
    for table, column, col_type, default in _COMPENSATION_COLUMNS:
        if not util.column_exists(cr, table, column):
            _logger.info("Adding missing column %s.%s", table, column)
            cr.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type} DEFAULT {default}")


def _referenced(cr, table, record_id, ignored=()):
    for ref_table, ref_column, _, _ in util.get_fk(cr, table, quote_ident=False):
        if (ref_table, ref_column) in ignored:
            continue
        query = util.format_query(cr, "SELECT 1 FROM {} WHERE {} = %s LIMIT 1", ref_table, ref_column)
        cr.execute(query, [record_id])
        if cr.rowcount:
            return True
    return False


def _module_xmlids(cr, model, modules):
    cr.execute(
        """
        SELECT module, name, res_id
          FROM ir_model_data
         WHERE model = %s
           AND module = ANY(%s)
        """,
        [model, list(modules)],
    )
    return cr.fetchall()


def _keep_record(cr, module, name, record_id):
    new_xmlid = f"__export__.{module}_{name}"
    util.rename_xmlid(cr, f"{module}.{name}", new_xmlid, noupdate=True)
    _logger.info("Kept %s.%s (id %s) as %s", module, name, record_id, new_xmlid)


def keep_used_records(cr, modules):
    kept_products = []
    for module, name, product_id in _module_xmlids(cr, "product.product", modules):
        if _referenced(cr, "product_product", product_id):
            _keep_record(cr, module, name, product_id)
            kept_products.append(product_id)

    for module, name, template_id in _module_xmlids(cr, "product.template", modules):
        cr.execute(
            "SELECT 1 FROM product_product WHERE product_tmpl_id = %s AND id = ANY(%s::int[])",
            [template_id, kept_products],
        )
        if cr.rowcount or _referenced(
            cr, "product_template", template_id, ignored={("product_product", "product_tmpl_id")}
        ):
            _keep_record(cr, module, name, template_id)

    for module, name, uom_id in _module_xmlids(cr, "uom.uom", modules):
        if _referenced(cr, "uom_uom", uom_id):
            _keep_record(cr, module, name, uom_id)


def uninstall_modules(cr):
    """Uninstall modules that are no longer needed or compatible with version 19.0."""
    modules_to_uninstall = [
        "fleet_product_rules_renting",
        "pos_hr_minimal_rights",
        "product_label_layout",
        "recurring_sale_order_app",
        "recurring_sale_order_app_features",
        "l10n_do_hr_maintenance",
        "l10n_do_hr_fleet",
        "l10n_do_hr_course",
        "l10n_do_hr_recurrent_news",
        "l10n_do_ecf_status_check",
        "l10n_do_sign_to_xml",
        "hr_course",
        "advanced_web_domain_widget",
        "looker_connector",
        "stock_account_fields_tracking",
        "account_invoice_rate",
        "account_payment_widget_amount",
        "sale_product_template_tags",
        "product_cost_security",
        "l10n_do_credit_note_ecf",
        "sale_discount_display_amount",
        "simplify_access_management",
        "stock_mts_mto_rule",
        "pos_lot_selection",
        "l10n_do_sale_pos_backend",
        "sale_pos_backend",
        "sale_pos_backend_card_bin_promotion",
        "sale_pos_backend_card_bin_promotion_payments",
        "sale_pos_backend_journal_control",
        "sale_pos_backend_multi_journal_payment",
        "sale_pos_backend_part_number",
        "sale_pos_backend_warranty_reports",
        "sale_pos_session_link",
        "product_analytic",
        "product_pricelist_direct_print",
        "website_sale_suggest_create_account",
        "website_store_pickup",
        "stock_inventory_group_by_category",
        # windiescorp modules discarded during the 13.0 -> 19.0 migration
        "account_multicurrency_reconcile_patch",
        "multiple_delivery_products",
        "purchase_discount",
        "serial_traceability_lifedate",
        "serial_traceability_remove_date",
        "stock_inventory_forecasted_report",
        "website_base_filter_attribute",
        "website_product_brands",
        "website_product_sorting_and_shopping",
        "windies_invoice_template_stock",
        "odoo_document_printer_customization_base",
        "odoo_document_printer_customization_cecomsa",
        "odoo_document_printer",
        # no longer used; no code in 19.0
        "l10n_do_document_pools_pre_migration_scripts",
        # EPIC BIM modules discarded during the 13.0 -> 19.0 migration;
        "bim_code_product",
        "bim_crm",
        "bim_gantt_view_community",
        "bim_gantt_view_enterprise",
        "bim_mrp",
        "bim_project",
        "bim_sales",
        "bim_workorder",
        "base_bim_2",
        "folder_view",
        "hierarchy_view",
        "account_rest_api",
        "partner_rest_api",
        "payment_rest_api",
        "product_rest_api",
        "purchase_rest_api",
        "base_rest",
        "restapi",
        "base_patch",
        "bi_all_in_one_hide",
        "generic_read_only_user_app",
        "account_purchase_discount",
        "account_discount",
        "web_digital_sign",
    ]

    keep_used_records(cr, modules_to_uninstall)

    _logger.info("Starting uninstall process for %d modules.", len(modules_to_uninstall))

    uninstalled_count = 0
    not_installed_count = 0
    failed_count = 0

    for module_name in modules_to_uninstall:
        try:
            if util.module_installed(cr, module_name):
                _logger.info("Attempting to uninstall module: %s", module_name)
                util.uninstall_module(cr, module_name)
                uninstalled_count += 1
                _logger.info("Successfully uninstalled module: %s.", module_name)
            else:
                not_installed_count += 1
                _logger.debug("Module %s is not installed, skipping.", module_name)
        except Exception:
            failed_count += 1
            _logger.error("Failed to uninstall module %s.", module_name, exc_info=True)

    _logger.info(
        "Uninstall process completed. Uninstalled: %d, Not installed: %d, Failed: %d",
        uninstalled_count,
        not_installed_count,
        failed_count,
    )


def install_modules(cr):
    """Install the modules that replace the ones retired above."""
    util.force_install_module(cr, MODULE_TO_INSTALL)
    _logger.info("Successfully installed module: %s.", MODULE_TO_INSTALL)


def migrate(cr, version):
    ensure_compensation_columns(cr)
    uninstall_modules(cr)
    install_modules(cr)
