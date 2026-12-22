'use client'

import { useEffect } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useQuery } from '@tanstack/react-query'
import { parseAsInteger, parseAsString, useQueryStates } from 'nuqs'

import UserTopbar from '@/components/user/topbar'
import OrderPaymentButton from '@/components/order/payment-button'
import OrderReceiptLink from '@/components/order/receipt-link'
import OrderStatusBadge from '@/components/order/status-badge'
import PageSelector from '@/components/page-selector'
import { LoadError } from '@/components/load-error'
import { PageLoading } from '@/components/loading'
import Tooltip from '@/components/ui/tooltip'
import { selectClass } from '@/components/ui/form'
import { navLinkClass } from '@/components/ui/nav'

import { useSession } from '@/lib/session'
import { useSite } from '@/lib/site'
import { orderKeys, loadOrders, getLastOrder } from '@/lib/queries'

import moment from '@/lib/moment'

const orderListParams = {
  page: parseAsInteger.withDefault(1),
  filter: parseAsString.withDefault(''),
  track: parseAsString, // "?track" without a value opens the last order
}

const orderPathname = (id: number) => `/user/orders/${id}/`

// Shown by the static page until the query is read in the browser
export function OrderListLoading() {
  return (
    <>
      <UserTopbar>
        <div className="me-4 flex w-full text-center text-overlap">&nbsp;</div>
      </UserTopbar>
      <PageLoading />
    </>
  )
}

const thClass = 'p-3 text-start font-medium text-heading'

export default function OrderList() {
  const [{ page, filter, track }, setParams] = useQueryStates(orderListParams)
  const router = useRouter()
  const { status } = useSession()
  const { site } = useSite()

  const { data: lastOrder, error: lastOrderError, refetch: refetchLastOrder } = useQuery({
    queryKey: orderKeys.last(),
    queryFn: () => getLastOrder(),
    enabled: status === 'authenticated' && track !== null
  })
  const lastOrderFailed = track !== null && lastOrder === undefined && lastOrderError !== null

  // keep showing the loader until redirected to the last order, if there is one, or the request fails
  const isTracking = track !== null && !lastOrderFailed && !(lastOrder !== undefined && !lastOrder.id)

  useEffect(() => {
    if (isTracking && lastOrder?.id)
      router.push(orderPathname(lastOrder.id))
  }, [lastOrder, router, isTracking])

  // pending until the session and the site are loaded too, so the list doesn't say there are no orders meanwhile.
  // Only the orders made on this site are listed, the site is the same for every query of the storefront.
  // A failed load keeps the orders loaded before, if any.
  // eslint-disable-next-line @tanstack/query/exhaustive-deps
  const { data: orders, isPending, error, refetch } = useQuery({
    queryKey: orderKeys.list(page, filter),
    queryFn: () => loadOrders(page, filter, site.id),
    enabled: status === 'authenticated' && site.id !== undefined
  })

  // the filter is kept in the query, a new filter starts from the first page
  const onFilterChanged = (value: string) => setParams({ filter: value || null, page: null })

  return (
    <>
      <UserTopbar>
        <div className="me-4 flex flex-nowrap items-center sm:me-6">
          {orders !== undefined && !isTracking && (orders.results.length > 0 || !!filter) ? (
            <>
              <label className="me-2 hidden text-sm whitespace-nowrap text-overlap opacity-75 sm:block" htmlFor="sw-order-filter">Отображать:</label>
              <select className={selectClass()} id="sw-order-filter" value={filter} onChange={(e) => onFilterChanged(e.target.value)}>
                <option value="">Все</option>
                <option value="active">Активные</option>
                <option value="done">Выполненные</option>
                <option value="canceled">Отмененные</option>
              </select>
            </>
          ) : (
            <div className="me-4 flex w-full text-center text-overlap">&nbsp;</div>
          )}
        </div>
      </UserTopbar>

      {lastOrderFailed ? (
        <LoadError error={lastOrderError} retry={() => refetchLastOrder()} />
      ) : orders !== undefined && !isTracking && orders.results.length > 0 ? (
        <>
          <div className="overflow-x-auto text-md">
            <table className="w-full align-top">
              <thead>
                <tr className="border-b border-[#bccad9] align-bottom">
                  <th className={thClass}><span className="hidden sm:inline">Заказ </span>№</th>
                  <th className={thClass}>Дата<span className="hidden sm:inline"> оформления</span></th>
                  <th className={thClass}>Статус</th>
                  <th className={`${thClass} hidden sm:table-cell`}>Сумма</th>
                </tr>
              </thead>
              <tbody>
                {orders.results.map((order) => (
                  <tr key={order.id} onClick={() => router.push(orderPathname(order.id))} className="cursor-pointer border-b hover:bg-black/5">
                    <td className="px-3 py-4">
                      <Link className={`${navLinkClass()} text-sm font-medium`} href={orderPathname(order.id)}>
                        {order.id}
                      </Link>
                    </td>
                    <td className="px-3 py-4">
                      <Tooltip content={moment(order.created).format('LLL')}>
                        <span>{moment(order.created).calendar().toLowerCase()}</span>
                      </Tooltip>
                    </td>
                    <td className="px-3 py-4">
                      <OrderStatusBadge status={order.status} text={order.status_text} />
                      {order.in_checkout && (
                        <Link className="mt-1 block text-sm" href={`/checkout/details/?order=${order.id}`} onClick={(e) => e.stopPropagation()}>
                          Завершить оформление
                        </Link>
                      )}
                    </td>
                    <td className="hidden px-3 py-4 sm:table-cell">
                      {order.total.toLocaleString('ru')}<small>&nbsp;руб</small>
                      {order.payable && (
                        <span className="ps-2">
                          <OrderPaymentButton orderId={order.id} iconOnly />
                        </span>
                      )}
                      {order.receipt_url && (
                        <span className="ps-2">
                          <OrderReceiptLink url={order.receipt_url} iconOnly />
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {orders.totalPages > 1 && (
            <PageSelector
              pathname="/user/orders/"
              query={filter ? { filter } : {}}
              totalPages={orders.totalPages}
              currentPage={orders.currentPage} />
          )}
        </>
      ) : (isPending || isTracking) ? (
        <PageLoading />
      ) : orders === undefined ? (
        <LoadError error={error} retry={() => refetch()} />
      ) : (
        <p className="mb-4 text-xl font-light">У вас нет {
          filter === 'active' ? "активных"
            : filter === 'done' ? "выполненных"
              : filter === 'canceled' ? "отменённых"
                : "оформленных"
        } заказов</p>
      )}
    </>
  )
}
