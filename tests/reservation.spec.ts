import { APIRequestContext, Page } from '@playwright/test'

import type { ProductInfo, StoreInfo } from '@/lib/types'

import { test, expect, gotoHydrated } from './fixtures'
import { findSewingMachines } from './api'
import { FakeBackend } from './fake-backend'
import { typePhone } from './phone'

// Store assistants reserve a product at their store for a customer, see components/product/reserve.tsx.
// The fake backend answers orders/reserve/; the product page and the stores are real.

async function loadStores(request: APIRequestContext) {
  const response = await request.get('/api/v0/stores/')
  expect(response.ok()).toBeTruthy()
  return await response.json() as StoreInfo[]
}

// A day in the calendar, counted from today in Moscow as the calendar and Django count it
function moscowDay(offset: number) {
  const today = new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/Moscow' }).format(new Date())
  const day = new Date(`${today}T00:00:00Z`)
  day.setUTCDate(day.getUTCDate() + offset)
  return {
    iso: day.toISOString().slice(0, 10),
    text: new Intl.DateTimeFormat('ru', { day: 'numeric', month: 'long', timeZone: 'UTC' }).format(day),  // "3 декабря"
  }
}

async function openProduct(page: Page, product: ProductInfo) {
  await gotoHydrated(page, `/products/${product.code}/`)
}

const reserveButton = (page: Page) => page.getByRole('button', { name: 'Зарезервировать', exact: true })

async function setUp(backend: FakeBackend, request: APIRequestContext, available: number[]) {
  const [product] = await findSewingMachines(request, { instock: '1' })
  const stores = (await loadStores(request)).slice(0, available.length)
  backend.addProducts(product)
  backend.setReserveAvailability(product.id, stores.map((store, index) => ({ store, available: available[index] })))
  return { product, stores }
}

test('a customer gets no reserve button and asks nothing about it', async ({ page, backend }) => {
  const [product] = await findSewingMachines(page.request, { instock: '1' })
  backend.signIn()
  const current = page.waitForResponse('**/api/v0/users/current/')
  await openProduct(page, product)
  await current
  await expect(page.getByRole('button', { name: 'Наличие в магазинах' })).toBeVisible()
  await expect(reserveButton(page)).toHaveCount(0)
  expect(backend.requestsTo('GET', 'orders/reserve/')).toEqual([])
})

test('store assistant reserves a product for a customer', async ({ page, request, backend }) => {
  const { product, stores: [store] } = await setUp(backend, request, [3])
  backend.signIn({ store_assistant: true })
  await openProduct(page, product)

  await expect(page.getByText('В наличии в вашем магазине: 3 шт.')).toBeVisible()
  await expect(page.locator('b', { hasText: '3 шт.' })).toBeVisible()  // the quantity in bold
  await reserveButton(page).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByText('Резерв товара')).toBeVisible()

  // only the close button closes it
  await page.keyboard.press('Escape')
  await page.mouse.click(2, 2)
  await expect(dialog).toBeVisible()

  // the quantity stays within what the store has
  const quantity = dialog.getByLabel('Количество')
  await dialog.getByRole('button', { name: 'Добавить ещё одну' }).click()
  await dialog.getByRole('button', { name: 'Добавить ещё одну' }).click()
  await expect(quantity).toHaveValue('3')
  await expect(dialog.getByRole('button', { name: 'Добавить ещё одну' })).toBeDisabled()
  await quantity.fill('9')
  await expect(quantity).toHaveValue('3')
  await dialog.getByRole('button', { name: 'Убрать одну штуку' }).click()
  await expect(quantity).toHaveValue('2')

  // the name and the phone are checked before sending
  await dialog.getByRole('button', { name: 'Зарезервировать' }).click()
  await expect(dialog.getByText('Укажите имя покупателя')).toBeVisible()
  await expect(dialog.getByText('Укажите российский мобильный номер в формате +7 (999) 111-22-33')).toBeVisible()
  expect(backend.requestsTo('POST', 'orders/reserve/')).toEqual([])

  await dialog.getByLabel('Имя покупателя').fill('Иван')
  await typePhone(dialog.getByLabel('Телефон покупателя'), '9167654321')
  const calendar = dialog.getByRole('group', { name: 'Дата получения' })
  await expect(calendar.getByRole('button', { pressed: true })).toHaveAccessibleName(new RegExp(`^${moscowDay(0).text}, .*, сегодня$`))
  const collection = moscowDay(2)
  await calendar.getByRole('button', { name: new RegExp(`^${collection.text},`) }).click()
  await dialog.getByRole('button', { name: 'Зарезервировать' }).click()

  const order = backend.lastOrder()!
  await expect(dialog.getByText(`Заказ №${order.id} зарезервирован`)).toBeVisible()
  await expect(dialog.getByText(`Дата получения: ${collection.text}`)).toBeVisible()
  expect(backend.requestsTo('POST', 'orders/reserve/').map(({ body }) => body)).toEqual([
    { product: product.id, quantity: 2, name: 'Иван', phone: '+79167654321', date: collection.iso },
  ])
  expect(order.store?.id).toBe(store.id)

  await page.keyboard.press('Escape')
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: 'Закрыть' }).last().click()
  await expect(dialog).toBeHidden()
  // what is left after the reservation
  await expect(page.getByText('В наличии в вашем магазине: 1 шт.')).toBeVisible()
})

test('reservation shows what the backend refused', async ({ page, request, backend }) => {
  const { product, stores: [store] } = await setUp(backend, request, [2])
  backend.signIn({ store_assistant: true })
  await openProduct(page, product)

  await reserveButton(page).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Имя покупателя').fill('Иван')
  await typePhone(dialog.getByLabel('Телефон покупателя'), '9167654321')
  // sold in the meantime
  backend.setReserveAvailability(product.id, [{ store, available: 0 }])
  await dialog.getByRole('button', { name: 'Зарезервировать' }).click()
  await expect(dialog.getByText('Недостаточно товара на складе магазина')).toBeVisible()
  await expect(dialog.getByLabel('Имя покупателя')).toHaveValue('Иван')
})

test('reserve button is disabled when the store has none', async ({ page, request, backend }) => {
  const { product } = await setUp(backend, request, [0])
  backend.signIn({ store_assistant: true })
  await openProduct(page, product)

  await expect(page.getByText('Нет в наличии в вашем магазине', { exact: true })).toBeVisible()
  await expect(reserveButton(page)).toBeDisabled()
})

test('assistant of several stores chooses one', async ({ page, request, backend }) => {
  const { product, stores: [first, second, third] } = await setUp(backend, request, [1, 4, 0])
  backend.signIn({ store_assistant: true })
  await openProduct(page, product)

  // by the address alone, an assistant works in one city
  await expect(page.getByText(`В наличии в магазине ${first.address}: 1 шт.`, { exact: true })).toBeVisible()
  await expect(page.getByText(`В наличии в магазине ${second.address}: 4 шт.`, { exact: true })).toBeVisible()
  await expect(page.getByText(`Нет в наличии в магазине ${third.address}`, { exact: true })).toBeVisible()
  await reserveButton(page).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('button', { name: 'Добавить ещё одну' })).toBeDisabled()
  await dialog.getByRole('radio', { name: new RegExp(second.address.replaceAll(/[.*+?^${}()|[\]\\]/g, '\\$&')) }).check()
  await dialog.getByRole('button', { name: 'Добавить ещё одну' }).click()
  await dialog.getByLabel('Имя покупателя').fill('Иван')
  await typePhone(dialog.getByLabel('Телефон покупателя'), '9167654321')
  await dialog.getByRole('button', { name: 'Зарезервировать' }).click()

  await expect(dialog.getByText(/Заказ №\d+ зарезервирован/)).toBeVisible()
  expect(backend.requestsTo('POST', 'orders/reserve/').map(({ body }) => body)).toEqual([
    expect.objectContaining({ quantity: 2, store: second.id }),
  ])
})
