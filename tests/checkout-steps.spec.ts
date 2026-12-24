import { APIRequestContext, Page } from '@playwright/test'

import type { StoreInfo } from '@/lib/types'

import { findSewingMachines } from './api'
import { CDEK_QUOTES, DEFAULT_DELIVERY_OPTIONS, FakeBackend, UNPRICED } from './fake-backend'
import { test, expect, gotoHydrated } from './fixtures'

// The checkout steps after the cart (components/checkout/): the fake backend answers the order's delivery/ and
// complete/ as CheckoutMixin does, with CDEK's cities and points of its own; the products and the stores are real.

async function inCheckout(backend: FakeBackend, request: APIRequestContext, fields: Parameters<FakeBackend['addOrder']>[0] = {}) {
  const [product] = await findSewingMachines(request, { instock: '1' })
  backend.signIn({ name: 'Анна Иванова', email: 'anna@example.com' })
  return backend.addOrder({ items: [{ product }], in_checkout: true, city: 'Калуга', ...fields })
}

async function loadStores(request: APIRequestContext) {
  const response = await request.get('/api/v0/stores/')
  expect(response.ok()).toBeTruthy()
  return (await response.json() as StoreInfo[]).slice(0, 3)
}

const path = (step: string, id: number) => `/checkout/${step}/?order=${id}`

test('the buyer picks the order up at a store', async ({ page, request, backend }) => {
  const stores = await loadStores(request)
  backend.setDeliveryOptions([
    { delivery: 3, title: 'Самовывоз из магазина', description: 'Заберите заказ в магазине, который выберете', stores, cdek: false, notice: '' },
    ...DEFAULT_DELIVERY_OPTIONS,
  ])
  const order = await inCheckout(backend, request)

  await gotoHydrated(page, path('shipping', order.id))
  await page.getByRole('radio', { name: 'Самовывоз из магазина' }).check()
  // without a store the backend's message is shown by the list
  await page.getByRole('button', { name: 'Проверить заказ' }).click()
  await expect(page.getByText('Выберите магазин из списка')).toBeVisible()
  await page.getByLabel('Магазин:').selectOption(String(stores[1].id))
  await page.getByRole('button', { name: 'Проверить заказ' }).click()

  await expect(page).toHaveURL(new RegExp(`/checkout/review/\\?order=${order.id}$`))
  await expect(page.getByText(`Магазин: ${stores[1].city.name}, ${stores[1].address}`)).toBeVisible()
  expect(backend.lastOrder()).toMatchObject({ delivery: 3, store: { id: stores[1].id } })
})

test('CDEK to the door needs the address', async ({ page, request, backend }) => {
  const order = await inCheckout(backend, request, { address: '' })

  await gotoHydrated(page, path('shipping', order.id))
  await page.getByRole('radio', { name: 'СДЭК' }).check()
  // the city search starts from the order's city
  await expect(page.getByLabel('Город доставки:')).toHaveValue('Калуга')
  await page.getByRole('button', { name: 'Калуга, Калужская обл., Россия' }).click()
  await page.getByRole('radio', { name: 'До двери' }).check()
  await expect(page.getByText('Для доставки до двери укажите адрес.')).toBeVisible()
  await page.getByRole('radio', { name: 'При получении' }).check()
  await page.getByRole('button', { name: 'Проверить заказ' }).click()

  await expect(page.getByText('До двери: Калуга,')).toBeVisible()
  await page.getByRole('button', { name: 'Завершить оформление' }).click()
  const missing = page.getByText('Укажите адрес доставки.')
  await expect(missing).toBeVisible()
  expect(backend.lastOrder()?.checkout_completed).toBeNull()

  // the alert's link leads to the step that has the address
  await missing.getByRole('link', { name: 'Исправить' }).click()
  await expect(page).toHaveURL(new RegExp(`/checkout/details/\\?order=${order.id}$`))
  await page.getByLabel('Адрес доставки:').fill('ул. Ленина, 5, кв. 7')
  await page.getByRole('button', { name: 'Выбрать доставку' }).click()
  // the choice made before is kept
  await expect(page.getByText('Курьер СДЭК привезёт заказ по адресу: Калуга, ул. Ленина, 5, кв. 7.')).toBeVisible()
  await page.getByRole('button', { name: 'Проверить заказ' }).click()
  await page.getByRole('button', { name: 'Завершить оформление' }).click()
  await expect(page.getByText('Спасибо за заказ!')).toBeVisible()
  expect(backend.lastOrder()).toMatchObject({ delivery: 12, in_checkout: false, shipment: { mode: 'door', city_code: 438 } })
})

test('a CDEK pickup point and the steps that link back', async ({ page, request, backend }) => {
  const order = await inCheckout(backend, request, { delivery: 1, address: 'ул. Ленина, 5' })

  await gotoHydrated(page, path('review', order.id))
  const steps = page.getByRole('navigation', { name: 'Этапы оформления заказа' })
  await expect(steps.locator('[aria-current="step"]')).toHaveText(/Проверка/)
  await steps.getByRole('link', { name: /Доставка/ }).click()
  await expect(page).toHaveURL(new RegExp(`/checkout/shipping/\\?order=${order.id}$`))
  await expect(page.getByRole('radio', { name: 'Курьер' })).toBeChecked()

  await page.getByRole('radio', { name: 'СДЭК' }).check()
  await page.getByRole('button', { name: 'Калуга, Калужская обл., Россия' }).click()
  await expect(page.getByRole('radiogroup', { name: 'Куда доставить' }).getByRole('radio')).toHaveCount(2)
  await expect(page.getByRole('radiogroup', { name: 'Пункты выдачи' }).getByRole('radio')).toHaveCount(2)
  await page.getByRole('radio', { name: /ул\. Глаголева, 2А/ }).check()
  await page.getByRole('radio', { name: 'Банковской картой на сайте' }).check()
  await page.getByRole('button', { name: 'Проверить заказ' }).click()
  await expect(page.getByText('Пункт выдачи: Калуга, ул. Глаголева, 2А')).toBeVisible()
})

test('a parcel locker chosen earlier is shown, and changed to a pickup point', async ({ page, request, backend }) => {
  const order = await inCheckout(backend, request, {
    delivery: 12, address: '', delivery_info: 'СДЭК, постамат KLG5: Калуга, ул. Ленина, 10',
    shipment: { mode: 'postamat', point_code: 'KLG5', point_address: 'Калуга, ул. Ленина, 10', city_code: 438, city: 'Калуга', ...UNPRICED },
  })

  await gotoHydrated(page, path('review', order.id))
  await expect(page.getByText('Постамат: Калуга, ул. Ленина, 10')).toBeVisible()
  await page.getByRole('navigation', { name: 'Этапы оформления заказа' }).getByRole('link', { name: /Доставка/ }).click()

  await expect(page.getByRole('radio', { name: 'СДЭК' })).toBeChecked()
  await expect(page.getByRole('radio', { name: 'Пункт выдачи' })).toBeChecked()
  await expect(page.getByRole('radio', { name: 'Постамат' })).toHaveCount(0)
  // the locker isn't one of the pickup points
  await page.getByRole('button', { name: 'Проверить заказ' }).click()
  await expect(page).toHaveURL(new RegExp(`/checkout/shipping/\\?order=${order.id}$`))
  await page.getByRole('radio', { name: /ул\. Кирова, 1/ }).check()
  await page.getByRole('radio', { name: 'При получении' }).check()
  await page.getByRole('button', { name: 'Проверить заказ' }).click()
  await expect(page.getByText('Пункт выдачи: Калуга, ул. Кирова, 1')).toBeVisible()
  expect(backend.lastOrder()?.shipment).toMatchObject({ mode: 'office', point_code: 'KLG2' })
})

// Opens the shipping step and chooses CDEK's pickup point
async function chooseCdek(page: Page, id: number) {
  await gotoHydrated(page, path('shipping', id))
  await page.getByRole('radio', { name: 'СДЭК' }).check()
  await page.getByRole('button', { name: 'Калуга, Калужская обл., Россия' }).click()
  await page.getByRole('radio', { name: /ул\. Глаголева, 2А/ }).check()
}

test('the buyer chooses the price of CDEK and the payment', async ({ page, request, backend }) => {
  const order = await inCheckout(backend, request)
  const goods = order.total

  await chooseCdek(page, order.id)
  const tariffs = page.getByRole('radiogroup', { name: 'Стоимость и срок доставки' })
  const payments = page.getByRole('radiogroup', { name: 'Оплата заказа' })
  await expect(tariffs.getByRole('radio', { name: '460 руб, 5–6 рабочих дней' })).toBeChecked() // the cheapest
  await tariffs.getByRole('radio', { name: /^1.010 руб, 2 рабочих дня$/ }).check()
  // without a payment the backend's message is shown by the choice
  await page.getByRole('button', { name: 'Проверить заказ' }).click()
  await expect(payments.getByText('Выберите способ оплаты')).toBeVisible()
  await payments.getByRole('radio', { name: 'При получении' }).check()
  await page.getByRole('button', { name: 'Проверить заказ' }).click()

  await expect(page.getByText(/Стоимость и срок: 1.010 руб, 2 рабочих дня/)).toBeVisible()
  await expect(page.getByText('Стоимость доставки сообщит менеджер')).toHaveCount(0)
  expect(backend.lastOrder()).toMatchObject({ payment: 4, delivery_price: 1010, total: goods + 1010, shipment: { tariff_code: 62 } })

  // the choice is kept when the buyer comes back, and another place has prices of its own
  await page.getByRole('navigation', { name: 'Этапы оформления заказа' }).getByRole('link', { name: /Доставка/ }).click()
  await expect(tariffs.getByRole('radio', { name: /^1.010 руб/ })).toBeChecked()
  await expect(page.getByText('Без учёта доставки')).toBeVisible() // the choice changes the price
  await expect(payments.getByRole('radio', { name: 'При получении' })).toBeChecked()
  await page.getByRole('radio', { name: /ул\. Кирова, 1/ }).check()
  await expect(tariffs.getByRole('radio', { name: /^460 руб/ })).toBeChecked()
  await payments.getByRole('radio', { name: 'Банковской картой на сайте' }).check()
  await page.getByRole('button', { name: 'Проверить заказ' }).click()
  await expect(page.getByText('Банковской картой на сайте, когда менеджер подтвердит заказ')).toBeVisible()
  await page.getByRole('button', { name: 'Завершить оформление' }).click()
  await expect(page.getByText('Когда заказ можно будет оплатить картой, мы Вам сообщим.')).toBeVisible()
  expect(backend.lastOrder()).toMatchObject({ payment: 2, delivery_price: 460, shipment: { point_code: 'KLG2', tariff_code: 234 } })
})

test('one tariff and one payment need no choice', async ({ page, request, backend }) => {
  backend.setCdekQuotes({ tariffs: [{ tariff_code: 136, price_card: 0, price_cod: null, period_min: 1, period_max: 1 }], notice: '' })
  const order = await inCheckout(backend, request)

  await chooseCdek(page, order.id)
  await expect(page.getByText('бесплатно, 1 рабочий день')).toBeVisible()
  await expect(page.getByRole('radio', { name: 'Банковской картой на сайте' })).toBeChecked()
  await expect(page.getByRole('radio', { name: 'При получении' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Проверить заказ' }).click()
  await expect(page.getByText('Стоимость и срок: бесплатно, 1 рабочий день')).toBeVisible()
  expect(backend.lastOrder()).toMatchObject({ payment: 2, delivery_price: 0, shipment: { tariff_code: 136 } })
})

test('a delivery that is free only when prepaid tells both prices', async ({ page, request, backend }) => {
  backend.setCdekQuotes({ tariffs: [{ tariff_code: 136, price_card: 0, price_cod: 320, period_min: 8, period_max: 12 }], notice: '' })
  const order = await inCheckout(backend, request)

  await chooseCdek(page, order.id)
  await expect(page.getByText('бесплатно при оплате картой, 320 руб при оплате при получении, 8–12 рабочих дней')).toBeVisible()
})

test('an order that only a manager can price', async ({ page, request, backend }) => {
  const notice = 'В заказе есть негабаритный товар или требуется особая упаковка. С Вами свяжется менеджер и предложит варианты и стоимость доставки.'
  backend.setDeliveryOptions(DEFAULT_DELIVERY_OPTIONS.map(option => option.cdek ? { ...option, notice } : option))
  const order = await inCheckout(backend, request)

  await chooseCdek(page, order.id)
  await expect(page.getByText(notice)).toBeVisible()
  await expect(page.getByText('Оплата заказа')).toHaveCount(0)
  await page.getByRole('button', { name: 'Проверить заказ' }).click()
  await expect(page.getByText('Стоимость доставки, способ оплаты и время доставки согласует менеджер')).toBeVisible()
  expect(backend.lastOrder()).toMatchObject({ payment: 99, delivery_price: 0, shipment: { tariff_code: null, point_code: 'KLG1' } })
})

test('the checkout goes on without the prices', async ({ page, request, backend }) => {
  backend.setCdekQuotes(null)
  const order = await inCheckout(backend, request)

  await chooseCdek(page, order.id)
  await expect(page.getByText('Вы можете продолжить оформление: стоимость доставки сообщит менеджер.')).toBeVisible()
  // CDEK answers again
  backend.setCdekQuotes(CDEK_QUOTES)
  await page.getByRole('button', { name: 'Повторить' }).click()
  await expect(page.getByRole('radio', { name: '460 руб, 5–6 рабочих дней' })).toBeChecked()

  // nothing but a notice
  backend.setCdekQuotes({ tariffs: [], notice: 'Стоимость доставки сообщит менеджер.' })
  await page.getByRole('radio', { name: 'До двери' }).check()
  await expect(page.getByRole('alert').getByText('Стоимость доставки сообщит менеджер.')).toBeVisible()
  await page.getByRole('radio', { name: 'Пункт выдачи' }).check()
  await page.getByRole('radio', { name: /ул\. Кирова, 1/ }).check()
  await page.getByRole('button', { name: 'Проверить заказ' }).click()
  await expect(page.getByText('Пункт выдачи: Калуга, ул. Кирова, 1')).toBeVisible()
  expect(backend.lastOrder()).toMatchObject({ payment: 99, shipment: { tariff_code: null, point_code: 'KLG2' } })
})

test('a completed order shows the end of the checkout, an unfinished one is linked from the orders', async ({ page, request, backend }) => {
  const done = await inCheckout(backend, request, { in_checkout: false, checkout_completed: new Date().toISOString() })
  const unfinished = backend.addOrder({ in_checkout: true })

  await gotoHydrated(page, path('shipping', done.id))
  await expect(page).toHaveURL(new RegExp(`/checkout/complete/\\?order=${done.id}$`))
  await expect(page.getByText('Спасибо за заказ!')).toBeVisible()

  await gotoHydrated(page, '/user/orders/')
  await expect(page.getByRole('link', { name: 'Завершить оформление' })).toHaveCount(1)
  await page.getByRole('link', { name: 'Завершить оформление' }).click()
  await expect(page).toHaveURL(new RegExp(`/checkout/details/\\?order=${unfinished.id}$`))
})

test('the old confirmation address opens the checkout of the last order', async ({ page, request, backend }) => {
  const order = await inCheckout(backend, request)
  await page.addInitScript(id => window.sessionStorage.setItem('lastOrder', id), String(order.id))

  await page.goto('/confirmation/')
  await expect(page).toHaveURL(new RegExp(`/checkout/details/\\?order=${order.id}$`))
  await expect(page.getByLabel('Город:')).toHaveValue('Калуга')
})

test('without a last order the old confirmation address opens the orders', async ({ page, request, backend }) => {
  const order = await inCheckout(backend, request)

  await page.goto('/confirmation/')
  await expect(page).toHaveURL('/user/orders/')
  await expect(page.getByRole('link', { name: 'Завершить оформление' })).toHaveAttribute('href', `/checkout/details/?order=${order.id}`)
})
