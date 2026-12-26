"""Selling rules that apply only to Pureblue Automotive.

A rate below the item's minimum, or an item with no minimum set, is held for the
"Minimum Rate Approver" role. The minimums live on the site in the custom single
DocType "Automotive Minimum Rates". On a site without it these rules do nothing.
"""

import json

import frappe
from frappe import _
from frappe.utils import escape_html, flt, get_url_to_form

AUTOMOTIVE_COMPANY = "Pureblue Automotive Solution PVT. LTD."
APPROVER_ROLE = "Minimum Rate Approver"
RATES_DOCTYPE = "Automotive Minimum Rates"
RATE_TOLERANCE = 0.005

# The row a line was made from. A rate already agreed there is not checked again.
SOURCE_ROW = {
	"Sales Order": ("quotation_item", "Quotation Item"),
	"Sales Invoice": ("so_detail", "Sales Order Item"),
}


def applies_to(doc):
	if doc.company != AUTOMOTIVE_COMPANY:
		return False
	if doc.doctype == "Sales Invoice" and (doc.is_return or doc.is_opening == "Yes"):
		return False
	return doc.meta.has_field("custom_rate_needs_approval") and bool(
		frappe.db.exists("DocType", RATES_DOCTYPE)
	)


def is_approver():
	return APPROVER_ROLE in frappe.get_roles()


def stock_unit_rate(row):
	"""Rate after discounts, before GST, for one stock unit."""
	return flt(row.net_rate) / (flt(row.conversion_factor) or 1)


def agreed_on_source(doc, row):
	link_field, source_doctype = SOURCE_ROW.get(doc.doctype, (None, None))
	if not link_field or not row.get(link_field):
		return False

	source = frappe.db.get_value(
		source_doctype,
		row.get(link_field),
		["item_code", "net_rate", "conversion_factor", "docstatus"],
		as_dict=True,
	)
	return bool(
		source
		and source.docstatus == 1
		and source.item_code == row.item_code
		and stock_unit_rate(row) >= stock_unit_rate(source) - RATE_TOLERANCE
	)


def get_low_rows(doc):
	minimums = {
		row.item_code: row
		for row in frappe.get_all(
			"Automotive Minimum Rate Item",
			filters={"parent": RATES_DOCTYPE},
			fields=["item_code", "minimum_rate", "no_minimum"],
		)
	}

	low = []
	for row in doc.items:
		if not row.item_code or row.get("is_free_item"):
			continue
		minimum = minimums.get(row.item_code)
		if minimum:
			if minimum.no_minimum:
				continue
			if flt(minimum.minimum_rate) and stock_unit_rate(row) >= flt(minimum.minimum_rate) - RATE_TOLERANCE:
				continue
		if not agreed_on_source(doc, row):
			low.append(row)
	return low


def validate(doc, method=None):
	if doc.doctype == "Sales Invoice" and doc.company == AUTOMOTIVE_COMPANY:
		require_delivery_note(doc)

	if not applies_to(doc):
		if doc.meta.has_field("custom_rate_needs_approval"):
			doc.custom_rate_needs_approval = 0
			doc.custom_rate_approval_note = None
		return

	low = get_low_rows(doc)
	doc.custom_rate_needs_approval = 1 if low else 0
	doc.custom_rate_approval_note = ", ".join(dict.fromkeys(row.item_code for row in low)) or None


def require_delivery_note(doc):
	if doc.update_stock and not doc.is_return:
		frappe.throw(
			_("Untick Update Stock. Automotive goods go out on a delivery note first, then the invoice is made from it."),
			title=_("Delivery note needed"),
		)


def before_submit(doc, method=None):
	if not applies_to(doc) or not doc.custom_rate_needs_approval:
		return

	if not is_approver():
		frappe.throw(
			_("This has a rate below the minimum, or an item with no minimum set, so it is waiting for approval. Items: {0}").format(
				escape_html(doc.custom_rate_approval_note)
			),
			title=_("Waiting for approval"),
		)

	if doc.meta.has_field("custom_approved_low_rates"):
		doc.custom_approved_low_rates = json.dumps({row.name: flt(row.net_rate) for row in doc.items})


def before_update_after_submit(doc, method=None):
	"""Update Items on an approved order may not take a rate below what was approved."""
	if not applies_to(doc) or is_approver():
		return

	approved = json.loads(doc.get("custom_approved_low_rates") or "{}")
	not_approved = [
		row.item_code
		for row in get_low_rows(doc)
		if row.name not in approved or flt(row.net_rate) < flt(approved[row.name]) - RATE_TOLERANCE
	]
	if not_approved:
		frappe.throw(
			_("Only the approver can set these rates below the minimum: {0}").format(
				escape_html(", ".join(not_approved))
			),
			title=_("Approval needed"),
		)


def on_update(doc, method=None):
	"""Tell the approver once, when a draft starts to need approval."""
	if doc.docstatus != 0 or not applies_to(doc) or not doc.custom_rate_needs_approval:
		return

	before = doc.get_doc_before_save()
	if before and before.get("custom_rate_needs_approval"):
		return

	approvers = frappe.get_all(
		"Has Role", filters={"role": APPROVER_ROLE, "parenttype": "User"}, pluck="parent"
	)
	approvers = frappe.get_all("User", filters={"name": ["in", approvers], "enabled": 1}, pluck="name")
	if not approvers:
		return

	subject = _("{0} {1} for {2} needs your approval: rate below the minimum").format(
		_(doc.doctype), doc.name, doc.customer_name
	)
	for user in approvers:
		frappe.get_doc(
			{
				"doctype": "Notification Log",
				"type": "Alert",
				"for_user": user,
				"from_user": frappe.session.user,
				"document_type": doc.doctype,
				"document_name": doc.name,
				"subject": subject,
			}
		).insert(ignore_permissions=True)

	frappe.sendmail(
		recipients=approvers,
		subject=subject,
		message="{0}<br>{1}: {2}<br><a href='{3}'>{4}</a>".format(
			escape_html(subject),
			_("Items"),
			escape_html(doc.custom_rate_approval_note),
			get_url_to_form(doc.doctype, doc.name),
			_("Open it to approve"),
		),
		reference_doctype=doc.doctype,
		reference_name=doc.name,
	)
