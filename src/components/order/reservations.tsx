'use client'

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import moment from '@/lib/moment'

import { Dialog } from '@base-ui/react/dialog'
import { Tabs } from '@base-ui/react/tabs'
import { IconShoppingCartCheck, IconShoppingCartX } from '@tabler/icons-react'

import { ButtonLoading, PageLoading } from '@/components/loading'
import { moscowToday } from '@/components/product/reserve-calendar'
import ProductLink from '@/components/product/product-link'
import { Alert } from '@/components/ui/alert'
import { buttonClass } from '@/components/ui/button'
import { Modal, ModalBody, ModalFooter, ModalHeader } from '@/components/ui/modal'
import { navLinkClass, tabClass } from '@/components/ui/nav'
import Tooltip from '@/components/ui/tooltip'
import UserTopbar from '@/components/user/topbar'

import { errorMessage } from '@/lib/errors'
import { formatPhone } from '@/lib/format'
import { closeReservation, loadReservations, orderKeys, productKeys } from '@/lib/queries'
import { useSession } from '@/lib/session'
import { Reservation, ReservationOutcome, StoreReservations, User } from '@/lib/types'
import { storefront } from '@/storefront'

const thClass = 'p-3 text-start font-medium text-heading'
// The actions stay at the right edge while a table wider than a phone scrolls under them
const stickyClass = 'sticky right-0 bg-white'
const actionIcon = { size: 18, stroke: 1.5 }

// What each action does, in its button's label, the dialog that confirms it and that dialog's button
const OUTCOMES = {
  done: {
    label: 'Выдан покупателю',
    question: 'Резерв выдан покупателю?',
    variant: 'success',
    Icon: IconShoppingCartCheck,
  },
  canceled: {
    label: 'Отменить резерв',
    question: 'Отменить резерв?',
    variant: 'danger',
    Icon: IconShoppingCartX,
  },
} as const

const money = (value: number) => <>{value.toLocaleString('ru')}<small>&nbsp;руб</small></>

// A store assistant's reservations at their stores, in a tab of each store when there are several.
// The sidebar shows its link to store assistants only, and loads the same query for the count.
export default function StoreReservationList() {
  const { user, status } = useSession()
  const assistant = status === 'authenticated' && storefront.reservations && !!(user as User).store_assistant

  const { data: stores, isPending, isError, error } = useQuery({
    queryKey: orderKeys.reservations(),
    queryFn: loadReservations,
    enabled: assistant,
  })

  // the order and the action the dialog confirms; it stays while the dialog closes, which `confirming` starts
  const [pending, setPending] = useState<{ order: Reservation, outcome: ReservationOutcome }>()
  const [confirming, setConfirming] = useState(false)

  let content
  if (status === 'loading' || (assistant && isPending))
    content = <PageLoading />
  else if (!assistant)
    content = <p className="mb-4 text-xl font-light">Резервы видны только продавцам магазинов</p>
  else if (isError)
    content = <Alert variant="danger">{errorMessage(error)}</Alert>
  else if (stores!.length === 1)
    content = <StoreReservationTable orders={stores![0].orders} onAction={(order, outcome) => {
      setPending({ order, outcome })
      setConfirming(true)
    }} />
  else
    content = <StoreTabs stores={stores!} onAction={(order, outcome) => {
      setPending({ order, outcome })
      setConfirming(true)
    }} />

  return (
    <>
      <UserTopbar>
        <div className="me-4 flex w-full text-center text-overlap">&nbsp;</div>
      </UserTopbar>
      {content}
      <Modal show={confirming} onHide={() => setConfirming(false)}>
        {pending && (
          <ConfirmReservation key={`${pending.order.id}-${pending.outcome}`} {...pending} onDone={() => setConfirming(false)} />
        )}
      </Modal>
    </>
  )
}

type OnAction = (order: Reservation, outcome: ReservationOutcome) => void

function StoreTabs({ stores, onAction }: { stores: StoreReservations[], onAction: OnAction }) {
  return (
    <Tabs.Root defaultValue={stores[0]?.store.id}>
      <Tabs.List className="mb-2 flex flex-wrap border-b">
        {stores.map(({ store, orders }) => (
          <Tabs.Tab key={store.id} value={store.id} className={tabClass}>
            {store.address}
            {orders.length > 0 && <span className="ms-2 text-sm text-muted">{orders.length}</span>}
          </Tabs.Tab>
        ))}
      </Tabs.List>
      {stores.map(({ store, orders }) => (
        <Tabs.Panel key={store.id} value={store.id}>
          <StoreReservationTable orders={orders} onAction={onAction} />
        </Tabs.Panel>
      ))}
    </Tabs.Root>
  )
}

// The reserved orders of a store by collection date: each order's row, then a row of each of its products. A border
// separates the orders; the actions are beside the order and its products.
function StoreReservationTable({ orders, onAction }: { orders: Reservation[], onAction: OnAction }) {
  if (orders.length === 0)
    return <p className="my-4 text-xl font-light">Нет товаров в резерве</p>

  const today = moscowToday()

  return (
    // relative: the hidden header of the actions is placed in the scrolling box, not past the page's edge
    <div className="relative overflow-x-auto text-md">
      <table className="w-full">
        <thead>
          <tr className="border-b border-[#bccad9] align-bottom">
            <th className={thClass}>Заказ</th>
            <th className={thClass}>Покупатель</th>
            <th className={thClass}>Телефон</th>
            <th className={thClass}>Сумма</th>
            <th className={thClass}>Получение</th>
            <th className={`${thClass} ${stickyClass}`}><span className="sr-only">Действия</span></th>
          </tr>
        </thead>
        {orders.map((order) => {
          const date = order.delivery_handing_date
          return (
            <tbody key={order.id} className="border-b">
              <tr className="align-top">
                <td className="px-3 pt-4 pb-2">
                  <div className="font-bold text-heading">{order.id}</div>
                  <div className="text-sm whitespace-nowrap text-muted">{moment(order.created).format('DD.MM.YY HH:mm')}</div>
                </td>
                <td className="px-3 pt-4 pb-2">{order.name}</td>
                <td className="px-3 pt-4 pb-2 whitespace-nowrap">
                  <a className={navLinkClass()} href={`tel:${order.phone}`}>{formatPhone(order.phone)}</a>
                </td>
                <td className="px-3 pt-4 pb-2 font-bold whitespace-nowrap">{money(order.total)}</td>
                <td className={`px-3 pt-4 pb-2 whitespace-nowrap ${date && date < today ? 'text-danger' : ''} ${date === today ? 'font-bold' : ''}`}>
                  {date ? moment(date).format('DD.MM.YY') : '—'}
                </td>
                <td className={`px-3 py-4 align-middle ${stickyClass}`} rowSpan={order.items.length + 1}>
                  <div className="flex justify-end gap-2">
                    {(['done', 'canceled'] as const).map((outcome) => {
                      const { label, variant, Icon } = OUTCOMES[outcome]
                      return (
                        <Tooltip key={outcome} content={label}>
                          <button type="button" className={buttonClass({ variant, size: 'icon' })} aria-label={label}
                            onClick={() => onAction(order, outcome)}>
                            <Icon {...actionIcon} />
                          </button>
                        </Tooltip>
                      )
                    })}
                  </div>
                </td>
              </tr>
              {order.items.map((item, index) => (
                <tr key={item.product.id}>
                  <td colSpan={5} className={`px-3 text-sm ${index === order.items.length - 1 ? 'pb-4' : 'pb-1'}`}>
                    <ProductLink className="text-heading hover:text-primary" code={item.product.code}>
                      {item.product.whatis} {item.product.title}
                    </ProductLink>
                    {item.product.article && <span className="ms-2 whitespace-nowrap text-muted">арт. {item.product.article}</span>}
                    <span className="ms-2 whitespace-nowrap">{item.quantity}&nbsp;×&nbsp;{money(item.product_price)}</span>
                    {item.discount > 0 && <span className="ms-2 whitespace-nowrap text-muted">скидка {item.discount_text}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          )
        })}
      </table>
    </div>
  )
}

// The dialog that confirms closing a reservation, mounted for each order and action so that it starts afresh.
// A refusal, such as a reservation that a manager has closed meanwhile, is shown in it.
function ConfirmReservation({ order, outcome, onDone }: { order: Reservation, outcome: ReservationOutcome, onDone: () => void }) {
  const queryClient = useQueryClient()
  const { label, question, variant, Icon } = OUTCOMES[outcome]

  const { mutate, isPending, isError, error } = useMutation({
    mutationFn: closeReservation,
    onSuccess: onDone,
    onSettled: () => {
      // the list and the product's stock change with the reservation, and so do they when it was closed elsewhere
      queryClient.invalidateQueries({ queryKey: orderKeys.reservations() })
      queryClient.invalidateQueries({ queryKey: orderKeys.reserveAll() })
      for (const item of order.items)
        queryClient.invalidateQueries({ queryKey: productKeys.stock(item.product.id) })
    },
    meta: { inlineError: true },
  })

  return (
    <>
      <ModalHeader>
        <Dialog.Title className="text-h5 font-medium text-heading">{question}</Dialog.Title>
      </ModalHeader>
      <ModalBody>
        <p className="mb-2">
          Заказ <b>№{order.id}</b>, {order.name}, <span className="whitespace-nowrap">{formatPhone(order.phone)}</span>
        </p>
        <ul className="mb-0 list-disc ps-5 text-sm">
          {order.items.map((item) => (
            <li key={item.product.id}>{item.product.whatis} {item.product.title}, {item.quantity}&nbsp;шт.</li>
          ))}
        </ul>
        {isError && <Alert variant="danger" className="mt-4">{errorMessage(error)}</Alert>}
      </ModalBody>
      <ModalFooter>
        <Dialog.Close className={buttonClass({ variant: 'secondary', size: 'sm' })}>Назад</Dialog.Close>
        <button type="button" className={buttonClass({ variant, size: 'sm', shadow: true })} disabled={isPending}
          onClick={() => mutate({ id: order.id, status: outcome })}>
          <Icon size={16} stroke={1.5} className="me-2" />{label}
          {isPending && <ButtonLoading />}
        </button>
      </ModalFooter>
    </>
  )
}
