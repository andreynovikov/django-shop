"""
CDEK, the carrier, through its API v2 (https://apidoc.cdek.ru): the shipments of orders (shop.models.Shipment).

A seller (1C contractor) with a CDEK contract has a CdekAccount with the keys of the contract, and an order ships
through the account of its seller, which CDEK pays the cash on delivery out to.

Tracking (tracking.py, tasks.py): CDEK's statuses of a shipment's order move the order on. CDEK posts each new status
to the account's webhook (views.py), which tasks.sync_shipment() answers by reading the order from CDEK again, as the
post itself is not signed. CDEK stops posting to an address that keeps failing, so tasks.ensure_webhooks() renews the
subscriptions every few hours, and tasks.sync_open_shipments() polls the shipments on their way in case a post was
lost. Staff who create a CDEK order in CDEK's own account and type its number into an order of delivery "СДЭК" attach
it: tasks.attach_shipment() finds it by the number, and it is tracked from then on. A number that CDEK doesn't know,
that is of another contract, as when the buyer ships by their own, or that another order has, raises an alert on the
order (tasks.alert_order()).

The checkout (places.py, sewingworld/api/checkout.py): the buyer of a new order chooses a CDEK pickup point or the door
from CDEK's cities and points, through the account of the order's seller, and, when the shops can tell what the order is
packed in, the cheapest or the fastest delivery and how to pay for the order (offers.py). The choice is a draft
shipment, which tracking ignores.

The manager's part (shop/admin/order_cdek.py): on the order's page a manager chooses or changes the destination, gets
the price of each tariff for the order's boxes (packages.py, quotes.py) and what the buyer pays by the shops' rule
(pricing.py), and saves those of the tariff they choose in the draft. The draft becomes a CDEK order when the manager
asks, or by itself once the order is collected and paid (registration.py, tasks.register_shipment()), and may be
cancelled until CDEK takes the parcel in. printing.py gives the waybills and the labels. Staff may still create the
CDEK order in CDEK's own account: attaching its number fills the draft in place.

An order paid on delivery is paid once CDEK pays the money out to the seller: payouts.py reads CDEK's registries of the
payouts, which mark the orders paid and finished, or alert the managers when the customer paid another sum than the order costs, and
the receipts that CDEK gave the customers.

client.py sends the requests.
"""
