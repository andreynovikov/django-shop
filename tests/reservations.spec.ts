import { APIRequestContext, Page } from '@playwright/test'

import type { ProductInfo, StoreInfo } from '@/lib/types'
import { STATUS_CANCELED, STATUS_DONE, STATUS_RESERVED } from '@/components/order/status-badge'

import { test, expect, gotoHydrated } from './fixtures'
import { findSewingMachines } from './api'
import { FakeBackend } from './fake-backend'

// Store assistants list and close the reservations of their stores, see components/order/reservations.tsx.
// The fake backend answers orders/reservations/ and orders/{id}/reservation/; the products and the stores are real.

async function loadStores(request: APIRequestContext) {
  const response = await request.get('/api/v0/stores/')
  expect(response.ok()).toBeTruthy()
  return await response.json() as StoreInfo[]
}

// A day counted from today in Moscow, as YYYY-MM-DD, as the page compares the collection dates
function moscowDay(offset: number) {
  const today = new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/Moscow' }).format(new Date())
  const day = new Date(`${today}T00:00:00Z`)
  day.setUTCDate(day.getUTCDate() + offset)
  return day.toISOString().slice(0, 10)
}

// "2026-12-05" as the page shows it, "05.12.26"
const shown = (iso: string) => `${iso.slice(8, 10)}.${iso.slice(5, 7)}.${iso.slice(2, 4)}`

async function setUp(backend: FakeBackend, request: APIRequestContext, storeCount: number) {
  const products = await findSewingMachines(request, { instock: '1' })
  const stores = (await loadStores(request)).slice(0, storeCount)
  expect(stores).toHaveLength(storeCount)
  backend.addProducts(...products.slice(0, 2))
  backend.setAssistantStores(stores)
  return { products, stores }
}

// A customer's order reserved at the store, collected on the given day
function reserve(backend: FakeBackend, store: StoreInfo, product: ProductInfo, day: number, name = 'Иван', phone = '+79167654321') {
  const customer = backend.findUser(phone) ?? backend.addUser({ phone, name, username: '' })
  return backend.addOrder({
    status: STATUS_RESERVED,
    store,
    delivery_handing_date: moscowDay(day),
    name,
    phone,
    items: [{ product, quantity: 2 }],
  }, customer)
}

// The menu is collapsed below the lg breakpoint
async function openMenu(page: Page) {
  const menu = page.locator('aside')
  await expect(menu.getByRole('heading')).toBeVisible()  // the user's name: the menu, not its placeholder
  const toggle = menu.getByRole('button', { name: 'Личный кабинет' })
  if (await toggle.isVisible())
    await toggle.click()
}

const reservationsLink = (page: Page) => page.locator('aside').getByRole('link', { name: /Резервы/ })

test('a customer has no reservations and asks nothing about them', async ({ page, backend }) => {
  backend.signIn()
  await gotoHydrated(page, '/user/reservations/')
  await expect(page.getByText('Резервы видны только продавцам магазинов')).toBeVisible()
  await openMenu(page)
  await expect(page.locator('aside').getByRole('link', { name: /Заказы/ })).toBeVisible()
  await expect(reservationsLink(page)).toHaveCount(0)
  expect(backend.requestsTo('GET', 'orders/reservations/')).toEqual([])
})

test('assistant of one store sees its reservations by collection date', async ({ page, request, backend }) => {
  const { products: [machine, other], stores: [store] } = await setUp(backend, request, 1)
  backend.signIn({ store_assistant: true })
  const later = reserve(backend, store, machine, 3, 'Пётр', '+79161112233')
  const missed = reserve(backend, store, other, -1)
  const today = reserve(backend, store, machine, 0, 'Анна', '+79164445566')

  await gotoHydrated(page, '/user/profile/')
  await openMenu(page)
  await expect(reservationsLink(page)).toHaveText(/Резервы\s*3/)
  await reservationsLink(page).click()
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Резервы')

  const table = page.getByRole('table')
  await expect(table).toBeVisible()
  await expect(page.getByRole('tablist')).toHaveCount(0)  // one store, no tabs
  // the orders by collection date, each with a row of its products
  const ids = await table.locator('tbody').evaluateAll(bodies => bodies.map(body => body.querySelector('td div')?.textContent))
  expect(ids).toEqual([missed.id, today.id, later.id].map(String))

  const order = table.locator('tbody').first()
  await expect(order.getByText(String(missed.id), { exact: true })).toHaveCSS('font-weight', '700')
  await expect(order.getByRole('cell', { name: 'Иван' })).toBeVisible()
  await expect(order.getByRole('link', { name: '+7 (916) 765-43-21' })).toHaveAttribute('href', 'tel:+79167654321')
  await expect(order.getByRole('cell', { name: shown(moscowDay(-1)), exact: true })).toHaveClass(/text-danger/)  // missed
  await expect(table.locator('tbody').nth(1).getByRole('cell', { name: shown(moscowDay(0)), exact: true })).toHaveClass(/font-bold/)  // today
  const item = missed.items[0]
  await expect(order.getByRole('link', { name: new RegExp(other.title.replaceAll(/[.*+?^${}()|[\]\\]/g, '\\$&')) })).toHaveAttribute('href', `/products/${other.code}/`)
  await expect(order.getByText(`2 × ${item.product_price.toLocaleString('ru')}`)).toBeVisible()
  // the actions of the order are beside its products
  await expect(order.getByRole('button', { name: 'Выдан покупателю' })).toBeVisible()
  await expect(order.getByRole('button', { name: 'Отменить резерв' })).toBeVisible()
})

test('assistant of several stores sees them in tabs', async ({ page, request, backend }) => {
  const { products: [machine], stores: [first, second] } = await setUp(backend, request, 2)
  backend.signIn({ store_assistant: true })
  const atSecond = reserve(backend, second, machine, 1)

  await gotoHydrated(page, '/user/reservations/')
  const tabs = page.getByRole('tablist')
  // by the address alone, an assistant works in one city
  await expect(tabs.getByRole('tab')).toHaveText([first.address, `${second.address}1`])
  await expect(page.getByText('Нет товаров в резерве')).toBeVisible()
  await tabs.getByRole('tab', { name: second.address }).click()
  await expect(page.getByRole('tabpanel').getByText(String(atSecond.id), { exact: true })).toBeVisible()
})

for (const { outcome, label, question, status } of [
  { outcome: 'done', label: 'Выдан покупателю', question: 'Резерв выдан покупателю?', status: STATUS_DONE },
  { outcome: 'canceled', label: 'Отменить резерв', question: 'Отменить резерв?', status: STATUS_CANCELED },
]) {
  test(`assistant confirms the reservation is ${outcome}`, async ({ page, request, backend }) => {
    const { products: [machine], stores: [store] } = await setUp(backend, request, 1)
    backend.signIn({ store_assistant: true })
    const order = reserve(backend, store, machine, 1)
    const kept = reserve(backend, store, machine, 2, 'Пётр', '+79161112233')

    await gotoHydrated(page, '/user/reservations/')
    const row = page.locator('tbody').filter({ hasText: String(order.id) })
    await row.getByRole('button', { name: label }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByText(question)).toBeVisible()
    await expect(dialog.getByText(`Заказ №${order.id}, Иван, +7 (916) 765-43-21`)).toBeVisible()
    await expect(dialog.getByText(`${machine.title}, 2 шт.`)).toBeVisible()

    // going back changes nothing
    await dialog.getByRole('button', { name: 'Назад' }).click()
    await expect(dialog).toBeHidden()
    expect(backend.requestsTo('POST', /^orders\/\d+\/reservation\/$/)).toEqual([])

    await row.getByRole('button', { name: label }).click()
    await dialog.getByRole('button', { name: label }).click()
    await expect(dialog).toBeHidden()
    await expect(row).toHaveCount(0)
    await expect(page.locator('tbody').filter({ hasText: String(kept.id) })).toBeVisible()
    expect(backend.requestsTo('POST', `orders/${order.id}/reservation/`).map(({ body }) => body)).toEqual([{ status: outcome }])
    expect(backend.order(order.id)?.status).toBe(status)
    await openMenu(page)
    await expect(reservationsLink(page)).toHaveText(/Резервы\s*1/)
  })
}

test('a reservation closed meanwhile is told in the dialog', async ({ page, request, backend }) => {
  const { products: [machine], stores: [store] } = await setUp(backend, request, 1)
  backend.signIn({ store_assistant: true })
  const order = reserve(backend, store, machine, 1)

  await gotoHydrated(page, '/user/reservations/')
  const row = page.locator('tbody').filter({ hasText: String(order.id) })
  await row.getByRole('button', { name: 'Отменить резерв' }).click()
  backend.setOrderStatus(order.id, STATUS_DONE)  // a manager was first
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('button', { name: 'Отменить резерв' }).click()
  await expect(dialog.getByRole('alert')).toHaveText('Резерв уже снят')
  await expect(dialog.getByRole('button', { name: 'Отменить резерв' })).toBeEnabled()
  // the list behind it is loaded again
  await expect(row).toHaveCount(0)
  await expect(page.getByText('Нет товаров в резерве')).toBeVisible()
  expect(backend.order(order.id)?.status).toBe(STATUS_DONE)
})
