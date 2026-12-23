"""
The places an order is packed in, as CDEK takes them: its boxes (shop.models.Box), which staff add on the order's page
and put its items in. A single box holds the whole order, and a box without items holds a part of a product, such as
the table of a sewing machine. While an order has no boxes, its products may suggest one.
"""
import math

from shop.models import Box

from .client import ShippingError

GRAMS = 1000
DIMENSIONS = ('length', 'width', 'height')
NAME_LENGTH = 255
KEY_LENGTH = 50


def boxes_of(order):
    """ (the order's boxes, its items), as the database has them: the order may keep those from before a change """
    return list(order.boxes.order_by('pk')), list(order.items.filter(quantity__gt=0).select_related('product'))


def known_measures(items):
    """
    What the items tell of the box they are in, by the box's fields, in kg and cm: their weights added up, unless one is
    unknown, and the size of a single product
    """
    weights = [item.product.prom_weight * item.quantity for item in items]
    known = {'weight': round(sum(weights), 3)} if weights and all(weights) else {}
    if len(items) == 1 and items[0].quantity == 1:
        product = items[0].product
        known.update({side: getattr(product, side) for side in DIMENSIONS if getattr(product, side) > 0})
    return known


def measured(box):
    return box.weight > 0 and all(getattr(box, side) > 0 for side in DIMENSIONS)


def suggested_box(order, items):
    """ The box that the items suggest, not saved, or None when they don't tell all of it """
    box = Box(order=order, **known_measures(items))
    return box if measured(box) else None


def pack(order, suggest=False):
    """
    Completes what staff left out of the order's boxes, the order locked or being saved: a single box gets the items
    that are in none, and a weight or a size of zero becomes that of the products in the box. suggest gives an order
    without boxes the one that its products suggest.
    """
    boxes, items = boxes_of(order)
    if not boxes and suggest:
        box = suggested_box(order, items)
        if box is not None:
            box.save()
            boxes = [box]
    if len(boxes) == 1:
        order.items.exclude(box=boxes[0]).update(box=boxes[0])
        for item in items:
            item.box_id = boxes[0].pk
    for box in boxes:
        known = known_measures([item for item in items if item.box_id == box.pk])
        filled = [field for field in known if not getattr(box, field)]
        if filled:
            for field in filled:
                setattr(box, field, known[field])
            box.save(update_fields=filled)


def packed(order):
    """
    The order's places, [{'weight': grams, 'length', 'width', 'height': whole cm, 'items': [OrderItem]}]: its boxes, or
    the one that its products suggest. What staff have yet to tell of them raises ShippingError.
    """
    boxes, items = boxes_of(order)
    if not boxes:
        box = suggested_box(order, items)
        if box is None:
            raise ShippingError('не указаны коробки')
        boxes = [box]
    contents = {box.pk: [] for box in boxes}
    for item in items:
        box_id = boxes[0].pk if len(boxes) == 1 else item.box_id
        if box_id not in contents:
            raise ShippingError(f'не выбрана коробка товара {item.product.title}')
        contents[box_id].append(item)
    for box in boxes:
        if not measured(box):
            raise ShippingError(f'не указаны вес и размеры коробки {box.code}')
    return [{
        'weight': max(1, round(box.weight * GRAMS)), **{side: math.ceil(getattr(box, side)) for side in DIMENSIONS},
        'items': contents[box.pk],
    } for box in boxes]


def measures(place):
    """ The place's weight and size, as CDEK takes them """
    return {'weight': place['weight'], **{side: place[side] for side in DIMENSIONS}}


def product_key(product):
    return (product.article or product.code)[:KEY_LENGTH]


def unit_weights(place):
    """
    What a unit of each of the place's items weighs, in grams: the product's own weight, or an even share of what the
    known weights leave of the place's, all of it when they leave nothing. They are made less in proportion when they
    add up to more than the place, which staff may have weighed.
    """
    items = place['items']
    weights = [round(item.product.prom_weight * GRAMS) for item in items]
    unknown = sum(item.quantity for item, weight in zip(items, weights, strict=True) if not weight)
    if unknown:
        left = place['weight'] - sum(item.quantity * weight for item, weight in zip(items, weights, strict=True))
        share = left // unknown if left >= unknown else place['weight'] // sum(item.quantity for item in items)
        weights = [weight or share for weight in weights]
    total = sum(item.quantity * weight for item, weight in zip(items, weights, strict=True))
    if total > place['weight']:
        weights = [weight * place['weight'] // total for weight in weights]
    return [max(1, weight) for weight in weights]


def cdek_packages(order, payment):
    """
    The places as CDEK's order takes them. Each product has its price, the discount taken off, as its declared value,
    and payment(price), what CDEK collects for it. A line whose price doesn't divide evenly by its quantity goes as
    two positions, so that the sum stays exact, as on receipts.
    """
    result = []
    for number, place in enumerate(packed(order), 1):
        contents = []
        for item, weight in zip(place['items'], unit_weights(place), strict=True):
            for quantity, price in item.receipt_positions():
                contents.append({'name': item.product.title[:NAME_LENGTH], 'ware_key': product_key(item.product), 'payment': payment(price),
                                 'weight': weight, 'amount': quantity, 'cost': float(price)})
        if not contents:  # CDEK wants something in every place
            contents.append({'name': f'Часть товара заказа {order.pk}', 'ware_key': str(order.pk), 'payment': {'value': 0},
                             'weight': place['weight'], 'amount': 1, 'cost': 0})
        result.append({'number': str(number), **measures(place), 'items': contents})
    return result
