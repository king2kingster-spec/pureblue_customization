import frappe
from frappe.model.document import Document

from pureblue_customization.pureblue_customization.override.automotive import AUTOMOTIVE_COMPANY


def is_service_only(doc):
	"""True when every line is an item that is not kept in stock, such as transport."""
	if not doc.get("items"):
		return False
	return all(
		row.item_code and not frappe.get_cached_value("Item", row.item_code, "is_stock_item")
		for row in doc.items
	)


class AutomotiveServiceInvoice(Document):
	def so_dn_required(self):
		"""An automotive bill with no goods on it has nothing to deliver, so it needs no delivery note."""
		if self.company == AUTOMOTIVE_COMPANY and is_service_only(self):
			return
		super().so_dn_required()
