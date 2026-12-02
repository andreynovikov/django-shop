import { orderSearchParamsSerializer } from '@/lib/search-params'
import { Order, OrderInfo, PaginatedResult, ReserveAvailability, ReserveRequest } from '@/lib/types'
import { apiFetch, FormDataJson } from './fetch'

export const orderKeys = {
  all: ['orders'],
  lists: () => [...orderKeys.all, 'list'],
  list: (page: number, filter: string) => [...orderKeys.lists(), { page, filter }],
  last: () => [...orderKeys.lists(), 'last'],
  unpaid: () => [...orderKeys.lists(), 'unpaid'],
  details: () => [...orderKeys.all, 'detail'],
  detail: (id: number) => [...orderKeys.details(), id],
  receipt: (id: number) => [...orderKeys.detail(id), 'receipt'],
  // under orderKeys.all, so it is reset with the user (userReferences)
  reserve: (product: number) => [...orderKeys.all, 'reserve', product],
}

// Orders the session's basket. Its ID is the idempotency key: Django deletes the basket with the order, and a repeat
// with the same key gets that order back, so useCreateOrder (lib/order.ts) can retry a lost answer
export async function createOrder(basketId: number) {
  return await apiFetch<Order>('orders/', {
    method: 'POST',
    headers: { 'idempotency-key': String(basketId) },
  })
}

export async function createPreorder(product: number) {
  return await apiFetch<Order>('orders/preorder/', {
    body: { product },
  })
}

// What the store assistant's stores have of the product to reserve; 403 for anyone else
export async function loadReserveAvailability(product: number) {
  return await apiFetch<ReserveAvailability[]>(`orders/reserve/?product=${product}`)
}

// A store assistant reserves the product at their store for a customer: an order in status 3 ("в резерве")
export async function createReservation(body: ReserveRequest) {
  return await apiFetch<Order, ReserveRequest>('orders/reserve/', { body })
}

export async function loadOrders(page: number, filter: string, site?: number) {
  const url = 'orders/' + orderSearchParamsSerializer({
    page,
    filter: filter === '' ? null : filter,
    site
  })
  return await apiFetch<PaginatedResult<OrderInfo>>(url)
}

// The latest order still in progress (not done, finished or canceled), for order tracking
export async function getLastOrder() {
  return await apiFetch<{id: number | null}>('orders/last/', { method: 'POST' })
}

// The latest collected order that is still to be paid by card, transfer or credit
export async function getUnpaidOrder() {
  return await apiFetch<{id: number | null}>('orders/unpaid/', { method: 'POST' })
}

export async function loadOrder(id: number) {
  return await apiFetch<Order>(`orders/${id}/`)
}

// The receipt of a paid order that doesn't have its receipt_url yet: Django looks it up at YooKassa
export async function loadOrderReceipt(id: number) {
  return await apiFetch<{ url: string | null }>(`orders/${id}/receipt/`)
}

export async function updateOrder(id: number, body: FormDataJson) {
  return await apiFetch<Order, FormDataJson>(`orders/${id}/`, {
    body,
    method: 'PUT',
  })
}
