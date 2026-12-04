from odoo.upgrade import util


def migrate(cr, version):
    # OCA partner_manual_rank has no 20.0 release: odoo-pro forks it as partner_manual_rank_base
    # with the same fields and XML IDs. Its fields are computed from customer_rank/supplier_rank,
    # so there is no data to move.
    if util.module_installed(cr, "partner_manual_rank"):
        util.merge_module(cr, "partner_manual_rank", "partner_manual_rank_base")
