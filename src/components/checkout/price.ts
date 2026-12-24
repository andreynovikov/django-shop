import { DELIVERY_CDEK } from '@/components/order/status-badge'

import rupluralize from '@/lib/rupluralize'
import { Order } from '@/lib/types'

// The delivery's price and time in the checkout: CDEK's delivery of an order that a manager needn't price, see
// integrations/cdek/offers.py in django-shop

export function priceText(price: number) {
  return price > 0 ? `${price.toLocaleString('ru')} руб` : 'бесплатно'
}

export function daysText({ period_min, period_max }: { period_min: number, period_max: number }) {
  const days = period_min < period_max ? `${period_min}–${period_max}` : period_max
  return `${days} ${rupluralize(period_max, ['рабочий день', 'рабочих дня', 'рабочих дней'])}`
}

// The tariff of the order's delivery with its time, once it is priced, or null while a manager has yet to tell the price
export function pricedDelivery(order: Order) {
  const shipment = order.delivery === DELIVERY_CDEK ? order.shipment : null
  if (!shipment || shipment.tariff_code === null || shipment.tariff_code === undefined)
    return null
  return { price: order.delivery_price, period_min: shipment.period_min ?? 0, period_max: shipment.period_max ?? 0 }
}
