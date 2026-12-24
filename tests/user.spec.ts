import { Locator, Page } from '@playwright/test'

import type { Order, StoreInfo } from '@/lib/types'
import {
  DELIVERY_CDEK, DELIVERY_SELF, PAYMENT_CARD, PAYMENT_CREDIT, PAYMENT_TRANSFER, STATUS_CANCELED, STATUS_COLLECTED, STATUS_DELIVERED,
  STATUS_NEW, STATUS_SENT,
} from '@/components/order/status-badge'

import { findSewingMachines } from './api'
import { UNPRICED } from './fake-backend'
import { test, expect, gotoHydrated } from './fixtures'

let order: Order

// The topbar offers to pay the order once it is loaded, which can move the page under the mouse
async function waitForPayment(page: Page) {
  await expect(page.getByRole('banner').getByRole('button', { name: 'Оплатить заказ' })).toBeVisible()
}

test.beforeEach(({ backend }) => {
  backend.signIn()
  // collected and not paid yet, so the orders list shows the icon payment button
  order = backend.addOrder({
    created: '2026-10-20T14:30:00+03:00',
    status: STATUS_COLLECTED,
    status_text: 'Собран',
    payment: PAYMENT_CARD,
    payment_text: 'Картой',
    total: 25000,
  })
})

test('user menu is always shown on desktop', async ({ page, isMobile }) => {
  test.skip(isMobile, 'The menu is collapsed below the lg breakpoint')
  await page.goto('/user/orders/')
  const menu = page.locator('aside')
  await expect(menu.getByRole('link', { name: /Заказы/ })).toBeVisible()
  await expect(menu.getByRole('button', { name: 'Личный кабинет' })).toBeHidden()
})

test('user menu collapses on mobile', async ({ page, isMobile }) => {
  test.skip(!isMobile, 'The menu is collapsed below the lg breakpoint')
  await page.goto('/user/orders/')
  const menu = page.locator('aside')
  const toggle = menu.getByRole('button', { name: 'Личный кабинет' })
  const ordersLink = menu.getByRole('link', { name: /Заказы/ })

  await expect(ordersLink).toBeHidden()
  await toggle.click()
  await expect(ordersLink).toBeVisible()
  await toggle.click()
  await expect(ordersLink).toBeHidden()
})

// The menu and the header frame are in the account layout, the title comes from the @header slot
test('user menu switches account pages', async ({ page, isMobile }) => {
  await page.goto('/user/orders/')
  const menu = page.locator('aside')
  const toggle = menu.getByRole('button', { name: 'Личный кабинет' })
  const heading = page.getByRole('heading', { level: 1 })
  await expect(heading).toHaveText('Список заказов')

  const pages = [
    { link: /Профиль/, title: 'Профиль', path: '/user/profile/' },
    { link: /Заказы/, title: 'Список заказов', path: '/user/orders/' },
  ]
  for (const { link, title, path } of pages) {
    if (isMobile)
      await toggle.click()
    await menu.getByRole('link', { name: link }).click()

    await expect(page).toHaveURL(path)
    await expect(heading).toHaveText(title)
    await expect(page).toHaveTitle(`${title} - Швейный Мир`)
    if (isMobile)
      await expect(menu.getByRole('link', { name: link })).toBeHidden()
  }
})

test('orders list shows tooltips', async ({ page, isMobile }) => {
  test.skip(isMobile, 'Tooltips open on hover')
  await page.goto('/user/orders/')
  await waitForPayment(page)
  const row = page.locator('tbody tr', { hasText: order.id.toString() })
  const tooltip = page.getByRole('tooltip')

  await row.locator('td').nth(1).locator('span').hover()
  await expect(tooltip).toContainText('октября 2026')
  await expect(tooltip).toHaveAttribute('data-side', 'top')

  await page.mouse.move(0, 0)
  await expect(tooltip).toBeHidden()

  await row.getByRole('button', { name: 'Оплатить заказ' }).hover()
  await expect(tooltip).toHaveText('Оплатить заказ')
})

test('order page shows creation date in tooltip', async ({ page, isMobile }) => {
  test.skip(isMobile, 'Tooltips open on hover')
  await page.goto(`/user/orders/${order.id}/`)
  await waitForPayment(page)
  const tooltip = page.getByRole('tooltip')

  // the date under its caption in the page header
  await page.getByText('Дата оформления').filter({ visible: true }).locator('xpath=following-sibling::div[1]').hover()
  await expect(tooltip).toContainText('октября 2026')
  await expect(tooltip).toHaveAttribute('data-side', 'bottom')
})

test('orders list opens order details', async ({ page, request, backend, isMobile }) => {
  const [first, second] = await findSewingMachines(request)
  const storesResponse = await request.get('/api/v0/stores/')
  expect(storesResponse.ok()).toBeTruthy()
  const [store] = await storesResponse.json() as StoreInfo[]
  const pickup = backend.addOrder({ delivery: DELIVERY_SELF, store, items: [{ product: first, quantity: 2 }, { product: second }] })

  await page.goto('/user/orders/')
  const rows = page.locator('tbody tr')
  await expect(rows).toHaveCount(2)
  if (!isMobile)
    await expect(page.locator('aside').getByRole('link', { name: /Заказы/ })).toContainText('2')
  await rows.filter({ hasText: pickup.id.toString() }).click()

  await expect(page).toHaveURL(`/user/orders/${pickup.id}/`)
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(`Заказ №${pickup.id}`)
  await expect(page.getByRole('navigation', { name: 'breadcrumb' }).getByRole('link', { name: 'Заказы' })).toHaveAttribute('href', '/user/orders/')
  await expect(page.getByRole('heading', { name: first.title, exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: second.title, exact: true })).toBeVisible()
  await expect(page.getByRole('link', { name: `${store.city.name}, ${store.address}` })).toHaveAttribute('href', `/stores/${store.id}/`)
})

test('order shipped by CDEK shows its address and tracking code', async ({ page, backend }) => {
  const shipped = backend.addOrder({
    status: STATUS_SENT,
    delivery: DELIVERY_CDEK,
    address: 'Калуга, ул. Глаголева, 2А',
    delivery_tracking_number: '1106000001',
    delivery_info: 'СДЭК, г. Калуга, ул. Глаголева, 2А',
  })
  await page.goto(`/user/orders/${shipped.id}/`)

  const delivery = page.getByRole('listitem').filter({ hasText: 'Доставка СДЭК по адресу:' })
  await expect(delivery).toContainText('Калуга, ул. Глаголева, 2А')
  await expect(page.getByRole('listitem').filter({ hasText: 'Трек-код:' })).toContainText('1106000001')
  await expect(page.getByText('СДЭК, г. Калуга, ул. Глаголева, 2А')).toBeVisible()
})

test('order page names every way of delivery', async ({ page, backend }) => {
  const info = (order: { id: number }) => gotoHydrated(page, `/user/orders/${order.id}/`)
  const row = (text: string) => page.getByRole('listitem').filter({ hasText: text })

  await info(backend.addOrder({
    status: STATUS_SENT, delivery: 8, postcode: '248000', city: 'Калуга', address: 'ул. Ленина, 5', delivery_tracking_number: '80110000000001',
  }))
  await expect(row('Доставка Почтой России по адресу:')).toContainText('248000, Калуга, ул. Ленина, 5')
  await expect(row('Трек-код:')).toContainText('80110000000001')

  // a carrier the page has no text of its own for, with the pickup point in the managers' words
  await info(backend.addOrder({ status: STATUS_SENT, delivery: 9, address: 'ул. Ленина, 5', delivery_info: 'ОЗОН, Калуга, ул. Кирова, 1' }))
  await expect(row('Способ доставки:')).toContainText('OZON')
  await expect(page.getByText('ОЗОН, Калуга, ул. Кирова, 1')).toBeVisible()
  await expect(page.getByText('ул. Ленина, 5')).toHaveCount(0)

  // the city isn't said twice
  await info(backend.addOrder({ status: STATUS_SENT, delivery: 98, city: 'Москва', address: 'Москва, Тверская, 1' }))
  await expect(row('Экспресс-доставка по адресу:')).toHaveText('Экспресс-доставка по адресу: Москва, Тверская, 1')

  // nor what the checkout wrote of CDEK, while the managers' own line is there
  await info(backend.addOrder({
    status: STATUS_SENT, delivery: DELIVERY_CDEK, city: 'Калуга', address: 'ул. Ленина, 5', delivery_info: 'СДЭК до двери, Калуга\nПозвоните за час',
    shipment: { mode: 'door', point_code: '', point_address: '', city_code: 438, city: 'Калуга', ...UNPRICED },
  }))
  await expect(row('Доставка СДЭК по адресу:')).toContainText('Калуга, ул. Ленина, 5')
  await expect(page.getByText('Позвоните за час')).toBeVisible()
  await expect(page.getByText('СДЭК до двери')).toHaveCount(0)
})

test('collected bank-transfer order links to its bill', async ({ page, backend }) => {
  const transfer = backend.addOrder({ status: STATUS_COLLECTED, payment: PAYMENT_TRANSFER })
  await page.goto(`/user/orders/${transfer.id}/`)
  // the backend renders the bill, through the API proxy
  await expect(page.getByRole('link', { name: 'Скачать счёт для оплаты в любом банке' }))
    .toHaveAttribute('href', `/api/v0/orders/${transfer.id}/bill/`)
})

test('bank-transfer order can be paid by card as well', async ({ page, backend }) => {
  const transfer = backend.addOrder({ status: STATUS_COLLECTED, payment: PAYMENT_TRANSFER, total: 25000 })
  await gotoHydrated(page, `/user/orders/${transfer.id}/`)
  await expect(page.getByRole('link', { name: 'Скачать счёт для оплаты в любом банке' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Оплатить картой' }).last()).toBeVisible()
})

test('the backend decides whether an order can be paid online', async ({ page, backend, isMobile }) => {
  test.skip(isMobile, 'The sum column with the button is hidden on small screens')
  // collected and by card, but with nothing to pay: the backend's payable is false
  const empty = backend.addOrder({ status: STATUS_COLLECTED, payment: PAYMENT_CARD, total: 0 })
  await gotoHydrated(page, '/user/orders/')
  await expect(page.locator('tbody tr', { hasText: order.id.toString() }).getByRole('button', { name: 'Оплатить заказ' })).toBeVisible()
  await expect(page.locator('tbody tr', { hasText: empty.id.toString() }).getByRole('button')).toHaveCount(0)
  await gotoHydrated(page, `/user/orders/${empty.id}/`)
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(`Заказ №${empty.id}`)
  // the topbar offers the other order, the page none for this one, once it has loaded
  await expect(page.locator('main').getByText('Способ оплаты:')).toBeVisible()
  await expect(page.getByRole('banner').getByRole('button', { name: 'Оплатить заказ' })).toBeVisible()
  await expect(page.locator('main').getByRole('button', { name: 'Оплатить заказ' })).toHaveCount(0)
})

test('collected order that cannot be paid online says so', async ({ page, backend }) => {
  // no seller with a YooKassa shop, or a receipt to correct: the backend tells the managers
  const stuck = backend.addOrder({ status: STATUS_COLLECTED, payment: PAYMENT_CARD, total: 25000, unpayable: true })
  await gotoHydrated(page, `/user/orders/${stuck.id}/`)
  await expect(page.getByText('Оплатить этот заказ онлайн пока нельзя.')).toBeVisible()
  await expect(page.getByText('Пожалуйста, свяжитесь с нами, чтобы оплатить его.')).toBeVisible()
  await expect(page.locator('main').getByRole('button', { name: 'Оплатить заказ' })).toHaveCount(0)
  // one that waits to be collected tells when it can be paid instead
  const waiting = backend.addOrder({ status: STATUS_NEW, payment: PAYMENT_CARD, total: 25000 })
  await gotoHydrated(page, `/user/orders/${waiting.id}/`)
  await expect(page.getByText(/появится тут после согласования и завершения комплектования заказа/)).toBeVisible()
  await expect(page.getByText(/Вы получите сообщение об этом/)).toBeVisible()
  await expect(page.getByText('Оплатить этот заказ онлайн пока нельзя.')).toHaveCount(0)
  // the customer isn't told of the collection of a credit order
  const credit = backend.addOrder({ status: STATUS_NEW, payment: PAYMENT_CREDIT, total: 25000 })
  await gotoHydrated(page, `/user/orders/${credit.id}/`)
  await expect(page.getByText(/появится тут после согласования и завершения комплектования заказа/)).toBeVisible()
  await expect(page.getByText(/Вы получите сообщение об этом/)).toHaveCount(0)
})

test('order past collection, or canceled, says nothing of paying it', async ({ page, backend }) => {
  for (const status of [STATUS_CANCELED, STATUS_DELIVERED]) {
    const unpaid = backend.addOrder({ status, payment: PAYMENT_CARD, total: 25000 })
    await gotoHydrated(page, `/user/orders/${unpaid.id}/`)
    await expect(page.locator('main').getByText('Способ оплаты:')).toBeVisible()
    await expect(page.getByText(/появится тут после согласования/)).toHaveCount(0)
    await expect(page.getByText('Оплатить этот заказ онлайн пока нельзя.')).toHaveCount(0)
    await expect(page.locator('main').getByRole('button', { name: 'Оплатить заказ' })).toHaveCount(0)
  }
})

test('order paid in another tab is no longer offered for payment', async ({ page, backend }) => {
  await gotoHydrated(page, `/user/orders/${order.id}/`)
  const button = page.locator('main').getByRole('button', { name: 'Оплатить заказ' })
  await expect(button).toBeVisible()
  backend.setOrderPaid(order.id)
  await button.click()
  // the backend refuses with its reason, and the page loads the order again
  await expect(page.getByText('Заказ уже оплачен')).toBeVisible()
  await expect(button).toHaveCount(0)
  await expect(page.locator('main').getByText('Статус: оплачен')).toBeVisible()
})

// The bank sends the buyer straight back to the page they paid from (see the fake's pay/), and the order is paid only
// after the page has loaded, as YooKassa's callback reaches Django a moment later
async function payAndComeBack(page: Page, button: Locator) {
  // the page that is left has loaded, so the next load is the page that comes back
  await page.waitForLoadState('load')
  const back = page.waitForEvent('load')
  await button.click()
  await back
}

test('order page shows the payment that arrives after the buyer is back from the bank', async ({ page, backend }) => {
  await gotoHydrated(page, `/user/orders/${order.id}/`)
  // the order's details have the button at any width; the topbar's comes first, and from the md breakpoint only
  await payAndComeBack(page, page.getByRole('button', { name: 'Оплатить заказ' }).last())
  await expect(page).toHaveURL(`/user/orders/${order.id}/`)
  await expect(page.getByRole('button', { name: 'Оплатить заказ' }).last()).toBeVisible()

  backend.setOrderPaid(order.id)
  await expect(page.getByText('Статус: оплачен')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Оплатить заказ' })).toHaveCount(0)
})

test('orders list drops the payment buttons once the order is paid after the bank', async ({ page, backend, isMobile }) => {
  test.skip(isMobile, 'The sum column with the button is hidden on small screens')
  await gotoHydrated(page, '/user/orders/')
  const row = page.locator('tbody tr', { hasText: order.id.toString() })
  await payAndComeBack(page, row.getByRole('button', { name: 'Оплатить заказ' }))
  await expect(page).toHaveURL('/user/orders/')
  await waitForPayment(page)
  await expect(row.getByRole('button', { name: 'Оплатить заказ' })).toBeVisible()

  backend.setOrderPaid(order.id)
  await expect(row.getByRole('button', { name: 'Оплатить заказ' })).toHaveCount(0)
  await expect(page.getByRole('banner').getByRole('button', { name: 'Оплатить заказ' })).toHaveCount(0)
})

test('order page waits for a payment only after the bank', async ({ page, backend }) => {
  await gotoHydrated(page, `/user/orders/${order.id}/`)
  await expect(page.getByRole('button', { name: 'Оплатить заказ' }).last()).toBeVisible()
  const loads = backend.requestsTo('GET', `orders/${order.id}/`).length
  // longer than the polling interval after a payment
  await page.waitForTimeout(4000)
  expect(backend.requestsTo('GET', `orders/${order.id}/`)).toHaveLength(loads)
})

const RECEIPT_URL = 'https://consumer.1-ofd.ru/ticket?s=25000&fn=7380440903283577&i=2018&fp=3921617603&n=1'

test('orders list links to the receipt of a paid order', async ({ page, backend, isMobile }) => {
  test.skip(isMobile, 'The sum column is hidden on small screens')
  const paid = backend.addOrder({ payment: PAYMENT_CARD, paid: true, total: 25000, receipt_url: RECEIPT_URL })
  await page.goto('/user/orders/')
  await waitForPayment(page)
  const receipt = page.locator('tbody tr', { hasText: paid.id.toString() }).getByRole('link', { name: 'Кассовый чек' })
  await expect(receipt).toHaveAttribute('href', RECEIPT_URL)
  await expect(receipt).toHaveAttribute('target', '_blank')
  // only the paid order has one
  await expect(page.getByRole('link', { name: 'Кассовый чек' })).toHaveCount(1)

  await receipt.hover()
  await expect(page.getByRole('tooltip')).toHaveText('Кассовый чек')
})

test('order page links to the receipt under the payment status', async ({ page, backend }) => {
  const paid = backend.addOrder({ payment: PAYMENT_CARD, paid: true, total: 25000, receipt_url: RECEIPT_URL })
  await page.goto(`/user/orders/${paid.id}/`)
  await expect(page.getByText('Статус: оплачен')).toBeVisible()
  await expect(page.getByRole('link', { name: 'Посмотреть кассовый чек' })).toHaveAttribute('href', RECEIPT_URL)
})

test('order page looks up the receipt the order has no link to yet', async ({ page, backend }) => {
  const paid = backend.addOrder({ payment: PAYMENT_CARD, paid: true, total: 25000 })
  const unregistered = backend.addOrder({ payment: PAYMENT_CARD, paid: true, total: 25000 })
  backend.setReceiptLookup(paid.id, RECEIPT_URL)

  const lookup = page.waitForResponse(`**/api/v0/orders/${paid.id}/receipt/`)
  await page.goto(`/user/orders/${paid.id}/`)
  await lookup
  await expect(page.getByRole('link', { name: 'Посмотреть кассовый чек' })).toHaveAttribute('href', RECEIPT_URL)

  // nothing to show until YooKassa has it
  const none = page.waitForResponse(`**/api/v0/orders/${unregistered.id}/receipt/`)
  await page.goto(`/user/orders/${unregistered.id}/`)
  await none
  await expect(page.getByText('Статус: оплачен')).toBeVisible()
  await expect(page.getByRole('link', { name: 'Посмотреть кассовый чек' })).toHaveCount(0)
})

test('order page shows date, status and total once on any screen', async ({ page }) => {
  await page.goto(`/user/orders/${order.id}/`)
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(`Заказ №${order.id}`)
  // in the page header from the lg breakpoint, in a box under it below
  for (const caption of ['Дата оформления', 'Статус', 'Всего к оплате'])
    await expect(page.getByText(caption, { exact: true }).filter({ visible: true }), caption).toHaveCount(1)
})

test('orders of a user who signed in in another tab replace those shown', async ({ page, backend }) => {
  await page.goto('/user/orders/')
  const rows = page.locator('tbody tr')
  await expect(rows).toHaveCount(1)
  await expect(rows).toContainText(String(order.id))

  // the session is the browser's, so another tab can change the user
  const other = backend.signIn({ phone: '+79167654321', name: 'Другой покупатель' })
  const otherOrder = backend.addOrder({ total: 1000 }, other)
  // the user is checked again when the page becomes visible
  await page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')))

  await expect(rows).toHaveCount(1)
  await expect(rows).toContainText(String(otherOrder.id))
})
