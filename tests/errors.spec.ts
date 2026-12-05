import { Page } from '@playwright/test'

import type { ProductInfo } from '@/lib/types'
import { NETWORK_ERROR } from '@/lib/errors'
import { PAYMENT_CARD, STATUS_COLLECTED } from '@/components/order/status-badge'

import { findSewingMachines } from './api'
import { NO_PRODUCT, ORDER_FAILED, PAYMENT_FAILED } from './fake-backend'
import { test, expect, gotoHydrated } from './fixtures'

// Failed changes are told to the customer: the backend's message by the control, or in a toast (lib/errors.ts and
// query-client.ts). The fake backend fails them with failNext().

const toasts = (page: Page) => page.getByLabel('Уведомления')

// The cart notice is in the topbar from the lg breakpoint, below it is in the handheld toolbar; only one of them is shown
const cartCount = (page: Page) => page.getByRole('link', { name: 'Корзина', exact: true })
  .getByTitle('Товаров в корзине')

let product: ProductInfo
let other: ProductInfo

test.beforeEach(async ({ request, backend }) => {
  [product, other] = await findSewingMachines(request, { instock: '1' })
  backend.addProducts(product, other)
})

test('failed addition to the cart is told in a toast', async ({ page, backend }) => {
  backend.failNext('POST', /^baskets\/\d+\/add\/$/, { status: 400, body: { product: [NO_PRODUCT] } })
  await gotoHydrated(page, `/products/${product.code}/`)
  await page.getByRole('button', { name: 'Купить' }).click()

  await expect(toasts(page).getByText('Товар не добавлен в корзину')).toBeVisible()
  await expect(toasts(page).getByText(NO_PRODUCT)).toBeVisible()
  // the button can be tapped again
  await expect(page.getByRole('button', { name: 'Купить' })).toBeEnabled()
  expect(backend.basketItems).toEqual([])
})

test('lost connection is told as such', async ({ page, backend }) => {
  backend.failNext('POST', /^baskets\/\d+\/add\/$/, 'abort')
  await gotoHydrated(page, `/products/${product.code}/`)
  await page.getByRole('button', { name: 'Купить' }).click()

  await expect(toasts(page).getByText(NETWORK_ERROR)).toBeVisible()
})

test('addition to a basket deleted in another tab makes a new one quietly', async ({ page, backend }) => {
  backend.addBasket({ product: other })
  await gotoHydrated(page, `/products/${product.code}/`)
  await expect(cartCount(page)).toHaveText('1')
  // the page still has the basket it loaded
  backend.dropBasket()
  await page.getByRole('button', { name: 'Купить' }).click()

  await expect(page.getByRole('button', { name: 'Добавить ещё одну' })).toBeVisible()
  await expect(cartCount(page)).toHaveText('1')
  expect(backend.basketItems).toEqual([{ product: product.id, quantity: 1 }])
  await expect(toasts(page).getByText('Товар не добавлен в корзину')).toHaveCount(0)
})

test('change in a basket deleted in another tab shows the basket as it is', async ({ page, backend }) => {
  backend.addBasket({ product })
  await gotoHydrated(page, `/products/${product.code}/`)
  await expect(page.getByRole('button', { name: 'Добавить ещё одну' })).toBeVisible()
  backend.dropBasket()
  await page.getByRole('button', { name: 'Добавить ещё одну' }).click()

  await expect(page.getByRole('button', { name: 'Купить' })).toBeVisible()
  expect(backend.basketItems).toEqual([])
  await expect(toasts(page).getByText('Количество не изменено')).toHaveCount(0)
})

test('failed quantity change shows the basket quantity again, once', async ({ page, backend }) => {
  backend.addBasket({ product })
  const message = 'Убедитесь, что это значение меньше либо равно 32767.'
  backend.failNext('POST', /^baskets\/\d+\/update\/$/, { status: 400, body: { quantity: [message] } })
  await gotoHydrated(page, '/cart/')
  const quantity = page.getByRole('spinbutton')
  await quantity.fill('5')
  await quantity.press('Enter')

  await expect(toasts(page).getByText('Количество не изменено')).toBeVisible()
  await expect(toasts(page).getByText(message)).toBeVisible()
  await expect(quantity).toHaveValue('1')
  // the field doesn't send the refused quantity again after a pause
  await page.waitForTimeout(1500)
  expect(backend.requestsTo('POST', /^baskets\/\d+\/update\/$/)).toHaveLength(1)
  expect(backend.basketItems).toEqual([{ product: product.id, quantity: 1 }])
})

test('failed order is explained by the order button', async ({ page, backend }) => {
  const user = backend.signIn({ name: 'Анна Иванова' })
  backend.addBasket({ product })
  // the checkout retries a server error once
  backend.failNext('POST', 'orders/', { status: 500, body: { detail: ORDER_FAILED } }, 2)
  await gotoHydrated(page, '/cart/')
  await expect(page.getByText(`Добро пожаловать, ${user.name}!`)).toBeVisible()
  const button = page.locator('aside').getByRole('button', { name: 'Оформить заказ' })
  await button.click()

  await expect(page.locator('aside').getByRole('alert')).toHaveText(ORDER_FAILED)
  await expect(button).toBeEnabled()
  expect(backend.lastOrder()).toBeUndefined()
  // the next try goes through
  await button.click()
  await expect(page).toHaveURL(/\/confirmation\/$/)
})

test('order of a basket ordered in another tab shows the empty cart', async ({ page, backend }) => {
  const user = backend.signIn({ name: 'Анна Иванова' })
  backend.addBasket({ product })
  await gotoHydrated(page, '/cart/')
  await expect(page.getByText(`Добро пожаловать, ${user.name}!`)).toBeVisible()
  backend.dropBasket()
  await page.locator('aside').getByRole('button', { name: 'Оформить заказ' }).click()

  await expect(page.getByRole('heading', { name: 'Нет товаров' })).toBeVisible()
  expect(backend.requestsTo('POST', 'orders/')).toHaveLength(1)
  // the backend says the basket is gone, the cart loaded again shows it
  expect(backend.lastOrder()).toBeUndefined()
})

test('order details refused by the backend are explained by their field', async ({ page, backend }) => {
  backend.signIn({ name: 'Анна Иванова' })
  backend.addBasket({ product })
  await gotoHydrated(page, '/cart/')
  await page.locator('aside').getByRole('button', { name: 'Оформить заказ' }).click()
  await expect(page).toHaveURL(/\/confirmation\/$/)

  // as Django refuses an address it finds wrong; the request has to be valid for the contract check
  const message = 'Введите правильный адрес электронной почты.'
  backend.failNext('PUT', /^orders\/\d+\/$/, { status: 400, body: { email: [message] } })
  const form = page.locator('section form')
  await form.getByLabel('E-mail для уведомлений:').fill('anna@example.com')
  await form.getByRole('button', { name: 'Оформить заказ' }).click()
  await expect(form.getByText(message)).toBeVisible()
})

test('failed payment is told in a toast', async ({ page, backend }) => {
  backend.signIn()
  const order = backend.addOrder({ status: STATUS_COLLECTED, status_text: 'Собран', payment: PAYMENT_CARD, payment_text: 'Картой', total: 25000 })
  backend.failNext('POST', `orders/${order.id}/pay/`, { status: 502, body: { detail: PAYMENT_FAILED } })
  await gotoHydrated(page, `/user/orders/${order.id}/`)
  // the order's details have the button at any width; the topbar's comes first, and from the lg breakpoint only
  await page.getByRole('button', { name: 'Оплатить заказ' }).last().click()

  await expect(toasts(page).getByText(PAYMENT_FAILED)).toBeVisible()
  await expect(page).toHaveURL(new RegExp(`/user/orders/${order.id}/$`))
})

test('failed favorite shows the backend message', async ({ page, backend }) => {
  backend.failNext('POST', 'favorites/add/', { status: 400, body: { product: [NO_PRODUCT] } })
  await gotoHydrated(page, `/products/${product.code}/`)
  await page.getByRole('button', { name: 'Отложить' }).click()

  await expect(toasts(page).getByText('Товар не добавлен в избранное')).toBeVisible()
  await expect(toasts(page).getByText(NO_PRODUCT)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Отложить' })).toHaveAttribute('aria-pressed', 'false')
})
