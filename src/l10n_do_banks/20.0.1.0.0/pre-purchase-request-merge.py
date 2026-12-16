from odoo.upgrade import util


def migrate(cr, version):
    # OCA purchase_request has no 20.0 release: odoo-pro forks it as purchase_request_base
    # with the same models, tables and XML IDs.
    if util.module_installed(cr, "purchase_request"):
        util.merge_module(cr, "purchase_request", "purchase_request_base")
