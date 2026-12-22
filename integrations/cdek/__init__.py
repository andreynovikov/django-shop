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
or that another order has, raises an alert on the order (tasks.alert_order()).

The checkout (places.py, sewingworld/api/checkout.py): the buyer of a new order chooses a CDEK pickup point, a parcel
locker or the door from CDEK's cities and points, through the account of the order's seller. The choice is a draft
shipment, which tracking ignores until staff attach the CDEK order they created: attaching fills the draft in place.

client.py sends the requests.
"""
