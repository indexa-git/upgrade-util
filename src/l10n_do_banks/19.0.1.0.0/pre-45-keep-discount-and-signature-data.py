import logging

from odoo.upgrade import util

_logger = logging.getLogger(__name__)


def keep_purchase_line_discount(cr):
    if not (
        util.column_exists(cr, "purchase_order_line", "discount_percentage")
        and util.column_exists(cr, "purchase_order_line", "discount")
    ):
        return
    cr.execute(
        """
        UPDATE purchase_order_line
           SET discount = discount_percentage
         WHERE COALESCE(discount_percentage, 0) <> 0
           AND COALESCE(discount, 0) = 0
        """
    )
    _logger.info("Copied discount_percentage to discount on %d purchase order lines", cr.rowcount)


def keep_user_signatures(cr):
    if util.module_installed(cr, "sign"):
        cr.execute(
            """
            UPDATE ir_attachment a
               SET res_field = 'sign_signature'
             WHERE a.res_model = 'res.users'
               AND a.res_field = 'digital_signature'
               AND NOT EXISTS (
                   SELECT 1
                     FROM ir_attachment s
                    WHERE s.res_model = 'res.users'
                      AND s.res_field = 'sign_signature'
                      AND s.res_id = a.res_id
               )
            """
        )
        _logger.info("Moved %d user signatures to sign_signature", cr.rowcount)

    cr.execute(
        """
        UPDATE ir_attachment
           SET res_field = NULL
         WHERE res_model = 'res.users'
           AND res_field = 'digital_signature'
        """
    )
    if cr.rowcount:
        _logger.info("Kept %d user signatures as plain attachments of res.users", cr.rowcount)


def migrate(cr, version):
    keep_purchase_line_discount(cr)
    keep_user_signatures(cr)
