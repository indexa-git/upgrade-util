import logging

from odoo.addons.base.maintenance.migrations import util

_logger = logging.getLogger(__name__)

XLSX_REPORTS = [
    "account_followup_extra_features.partner_due_invoice_xlsx",
    "hr_payroll_import_inputs.hr_payroll_template_import_input",
]


def migrate(cr, version):
    for xmlid in XLSX_REPORTS:
        if util.ref(cr, xmlid):
            util.remove_record(cr, xmlid)
            _logger.info("Removed xlsx report %s.", xmlid)
    if util.module_installed(cr, "report_xlsx"):
        util.uninstall_module(cr, "report_xlsx")
        _logger.info("Uninstalled module report_xlsx.")
