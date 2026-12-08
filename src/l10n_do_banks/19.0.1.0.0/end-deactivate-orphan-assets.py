import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return

    cr.execute(
        """
        UPDATE ir_asset a
           SET active = FALSE
         WHERE a.active
           AND NOT EXISTS (
                   SELECT 1
                     FROM ir_module_module m
                    WHERE m.name = split_part(ltrim(a.path, '/'), '/', 1)
                      AND m.state = 'installed'
               )
        RETURNING a.id, a.path
        """
    )
    rows = cr.fetchall()

    _logger.info("Deactivated %s assets of modules that are not installed", len(rows))
    for asset_id, path in sorted(rows):
        _logger.info("  [%s] %s", asset_id, path)
