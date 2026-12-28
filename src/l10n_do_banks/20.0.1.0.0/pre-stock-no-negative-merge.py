from odoo.upgrade import util


def migrate(cr, version):
    # OCA stock_no_negative has no 20.0 release: odoo-pro forks it as stock_no_negative_base
    # with the same fields and XML IDs. The allow_negative_stock columns of products, product
    # categories and locations stay where they are, so the merge keeps their values.
    if util.module_installed(cr, "stock_no_negative"):
        util.merge_module(cr, "stock_no_negative", "stock_no_negative_base")
