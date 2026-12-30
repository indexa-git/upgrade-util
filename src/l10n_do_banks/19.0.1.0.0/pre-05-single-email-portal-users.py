"""Leave one email address on the contact of each portal user.

Odoo 19.0 rejects portal and public users with several addresses (odoo/odoo@768926bb17),
and the check stops the upgrade as soon as ``res.users.share`` is recomputed.

The address used to log in is kept, or the first one when none matches. The original
value is added to the notes of the contact.
"""

import logging

from markupsafe import Markup

from odoo.tools.mail import email_normalize, email_normalize_all

from odoo.upgrade import util

_logger = logging.getLogger(__name__)

_NOTE = Markup("<p>Correos antes de la migración a Odoo 19: %s</p>")


def migrate(cr, version):
    has_normalized = util.column_exists(cr, "res_partner", "email_normalized")
    cr.execute(
        """
        SELECT p.id, p.email, array_agg(u.login ORDER BY u.active DESC, u.id)
          FROM res_users u
          JOIN res_partner p ON p.id = u.partner_id
         WHERE u.share IS NOT FALSE
           AND p.email LIKE '%@%@%'
      GROUP BY p.id
      ORDER BY p.id
        """
    )
    with_login, with_first = [], []
    for partner_id, original, logins in cr.fetchall():
        emails = email_normalize_all(original)
        if len(emails) < 2:
            continue
        email = next((login for login in map(email_normalize, logins) if login in emails), None)
        (with_login if email else with_first).append(partner_id)
        email = email or emails[0]
        cr.execute(
            "UPDATE res_partner SET email = %s, comment = concat(comment, %s) WHERE id = %s",
            [email, str(_NOTE % original), partner_id],
        )
        if has_normalized:
            cr.execute("UPDATE res_partner SET email_normalized = %s WHERE id = %s", [email, partner_id])
    if with_login or with_first:
        _logger.info(
            "Contacts of portal users left with one email: %d with their login %s, %d with the first address %s.",
            len(with_login), with_login, len(with_first), with_first,
        )
