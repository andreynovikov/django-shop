import { Page } from '@playwright/test'

import type { ProductInfo } from '@/lib/types'

import { findSewingMachines } from './api'
import { test, expect, gotoHydrated, rubles } from './fixtures'
import { focusPhone, typePhone } from './phone'

async function buy(page: Page, product: ProductInfo) {
  await gotoHydrated(page, `/products/${product.code}/`)
  await page.getByRole('button', { name: 'Купить' }).click()
  // the product page offers to check out once the product is in the basket
  await expect(page.getByRole('link', { name: 'Оформить заказ' })).toBeVisible()
}

// The cart notice is in the topbar from the lg breakpoint, below it is in the handheld toolbar; only one of them is shown
const cartCount = (page: Page) => page.getByRole('link', { name: 'Корзина', exact: true })
  .getByTitle('Товаров в корзине')

const cartItem = (page: Page, product: ProductInfo) => page.locator('section > div')
  .filter({ has: page.getByRole('heading', { name: product.title, exact: true }) })

const orderedItems = (order: { items: { product: { id: number }, quantity: number }[] } | undefined) =>
  order?.items.map(({ product, quantity }) => ({ product: product.id, quantity }))

// checkout goes through product pages, the cart and the checkout steps after it (tests/checkout-steps.spec.ts)
test.slow()

test('anonymous buyer orders with a new phone', async ({ page, request, backend }) => {
  const [first, second] = await findSewingMachines(request, { instock: '1' })
  backend.addProducts(first, second)

  await buy(page, first)
  await buy(page, second)
  await expect(cartCount(page)).toHaveText('2')

  await page.goto('/cart/')
  const total = page.locator('aside h3')
  const quantity = cartItem(page, first).getByRole('spinbutton')
  await quantity.fill('3')
  await quantity.press('Enter')
  await expect(total).toHaveText(rubles(first.cost * 3 + second.cost))

  await cartItem(page, second).getByRole('button', { name: 'Удалить' }).click()
  await expect(cartItem(page, second)).toHaveCount(0)
  await expect(total).toHaveText(rubles(first.cost * 3))
  expect(backend.basketItems).toEqual([{ product: first.id, quantity: 3 }])

  const phone = page.getByRole('textbox', { name: 'Для продолжения укажите номер мобильного телефона:' })
  await focusPhone(phone)
  await typePhone(phone, '9161234567')
  await page.getByRole('checkbox', { name: /согласие на обработку персональных данных/ }).check()
  await page.getByRole('checkbox', { name: /условиями публичной оферты/ }).check()
  await page.locator('aside').getByRole('button', { name: 'Оформить заказ' }).click()

  await expect(page).toHaveURL(/\/checkout\/details\/\?order=\d+$/)
  const form = page.locator('section form')
  await form.getByLabel('Фамилия Имя Отчество:').fill('Анна Иванова')
  await form.getByLabel('E-mail для уведомлений:').fill('anna@example.com')
  await form.getByLabel('Город:').fill('Москва')
  await form.getByLabel('Индекс:').fill('125009')
  await form.getByLabel('Адрес доставки:').fill('Тверская, 1')
  await form.getByRole('button', { name: 'Выбрать доставку' }).click()

  await expect(page).toHaveURL(/\/checkout\/shipping\/\?order=\d+$/)
  await page.getByRole('radio', { name: 'Курьер' }).check()
  await page.getByRole('button', { name: 'Проверить заказ' }).click()
  await expect(page).toHaveURL(/\/checkout\/review\/\?order=\d+$/)
  await expect(page.getByText('Адрес: 125009, Москва, Тверская, 1')).toBeVisible()
  await page.getByRole('button', { name: 'Завершить оформление' }).click()
  await expect(page.getByText('Спасибо за заказ!')).toBeVisible()
  await expect(page).toHaveURL(/\/checkout\/complete\/\?order=\d+$/)

  const order = backend.lastOrder()
  expect(orderedItems(order)).toEqual([{ product: first.id, quantity: 3 }])
  expect(order).toMatchObject({
    phone: '+79161234567', name: 'Анна Иванова', email: 'anna@example.com', city: 'Москва', postcode: '125009', address: 'Тверская, 1',
    delivery: 1, in_checkout: false,
  })
  expect(order?.checkout_completed).not.toBeNull()
  // a new buyer is registered silently, without a code by SMS
  expect(backend.requestsTo('POST', 'users/login/').map(({ body }) => body)).toEqual([{ phone: '+79161234567', ctx: 'order' }])
  expect(backend.smsLog).toEqual([])
  expect(backend.basketItems).toEqual([])
  // the address typed for the order becomes the buyer's, and order mail waits until it is confirmed
  expect(backend.user).toMatchObject({ email: 'anna@example.com', email_verified: false, phone_verified: false })
  expect(backend.lastEmailLink('anna@example.com')).toBeDefined()
  await expect(page.getByText('Мы отправили на anna@example.com письмо со ссылкой для подтверждения адреса.')).toBeVisible()
})

test('signed in buyer orders right away', async ({ page, request, backend }) => {
  const [product] = await findSewingMachines(request, { instock: '1' })
  backend.addProducts(product)
  const user = backend.signIn({ name: 'Анна Иванова', email: 'anna@example.com', city: 'Калуга', address: 'Тверская, 1' })

  await buy(page, product)
  await page.goto('/cart/')
  await expect(page.getByText(`Добро пожаловать, ${user.name}!`)).toBeVisible()
  await page.locator('aside').getByRole('button', { name: 'Оформить заказ' }).click()

  await expect(page).toHaveURL(/\/checkout\/details\/\?order=\d+$/)
  const form = page.locator('section form')
  // the order is filled in from the profile
  await expect(form.getByLabel('Фамилия Имя Отчество:')).toHaveValue(user.name)
  await expect(form.getByLabel('E-mail для уведомлений:')).toHaveValue(user.email)
  await expect(form.getByLabel('Город:')).toHaveValue(user.city)
  await expect(form.getByLabel('Адрес доставки:')).toHaveValue(user.address)
  await form.getByRole('button', { name: 'Выбрать доставку' }).click()

  // CDEK to a pickup point of the city CDEK finds by the order's
  await page.getByRole('radio', { name: 'СДЭК' }).check()
  await page.getByRole('button', { name: 'Калуга, Калужская обл., Россия' }).click()
  await expect(page.getByRole('radio', { name: 'Пункт выдачи' })).toBeChecked()
  await page.getByRole('radio', { name: /ул\. Кирова, 1/ }).check()
  await page.getByRole('radio', { name: 'При получении' }).check()
  await page.getByRole('button', { name: 'Проверить заказ' }).click()
  await expect(page.getByText('Пункт выдачи: Калуга, ул. Кирова, 1')).toBeVisible()
  await page.getByRole('button', { name: 'Завершить оформление' }).click()
  await expect(page.getByText('Спасибо за заказ!')).toBeVisible()

  const order = backend.lastOrder()
  expect(orderedItems(order)).toEqual([{ product: product.id, quantity: 1 }])
  expect(order).toMatchObject({ delivery: 12, delivery_info: 'СДЭК, пункт выдачи KLG2: Калуга, ул. Кирова, 1', payment: 4 })
  expect(order?.shipment).toMatchObject({ mode: 'office', point_code: 'KLG2', city_code: 438 })
  expect(backend.requestsTo('POST', /\/check\/$/)).toEqual([])
  expect(backend.smsLog).toEqual([])
})

test('checkout reuses the basket key when the order response is lost', async ({ page, request, backend }) => {
  const [product] = await findSewingMachines(request, { instock: '1' })
  const user = backend.signIn({ name: 'Анна Иванова' })
  const basketId = backend.addBasket({ product })
  backend.dropNextOrderResponse()

  const keys: (string | undefined)[] = []
  page.on('request', request => {
    if (request.method() === 'POST' && new URL(request.url()).pathname === '/api/v0/orders/')
      keys.push(request.headers()['idempotency-key'])
  })

  await gotoHydrated(page, '/cart/')
  await expect(page.getByText(`Добро пожаловать, ${user.name}!`)).toBeVisible()
  await page.locator('aside').getByRole('button', { name: 'Оформить заказ' }).click()

  await expect(page).toHaveURL(/\/checkout\/details\/\?order=\d+$/)
  // the retry sends the same key, and the backend answers it with the order the lost answer had
  expect(keys).toEqual([String(basketId), String(basketId)])
  const order = backend.lastOrder()
  expect(orderedItems(order)).toEqual([{ product: product.id, quantity: 1 }])
  await expect(page.getByRole('heading', { name: `Заказ №${order?.id}` })).toBeVisible()
})

// The basket answers the pack size with its items: the site's being wholesale decides it
for (const wholesale of [false, true]) {
  test(`${wholesale ? 'wholesale site orders products sold in packs in whole packs' : 'retail site ignores packs'}`, async ({ page, request, backend }) => {
    const [product] = await findSewingMachines(request, { instock: '1' })
    backend.addProducts({ ...product, ws_pack_only: true, pack_factor: 6 })
    backend.wholesale = wholesale

    await buy(page, product)
    // the basket takes a whole pack of it
    expect(backend.basketItems).toEqual([{ product: product.id, quantity: wholesale ? 6 : 1 }])
    await page.goto('/cart/')
    const quantity = cartItem(page, product).getByRole('spinbutton')
    await expect(quantity).toHaveAttribute('step', wholesale ? '6' : '1')
    await quantity.fill('7')
    await quantity.press('Enter')

    await expect(quantity).toHaveValue(wholesale ? '12' : '7')
    await expect(cartItem(page, product).getByText('кратно 6')).toHaveCount(wholesale ? 1 : 0)
    await expect.poll(() => backend.basketItems).toEqual([{ product: product.id, quantity: wholesale ? 12 : 7 }])
    // the cart sent the quantity the basket keeps, so it has nothing to send after the pause in typing
    await page.waitForTimeout(1500)
    expect(backend.requestsTo('POST', /^baskets\/\d+\/update\/$/).map(({ body }) => body)).toEqual([{ product: product.id, quantity: wholesale ? 12 : 7 }])
  })
}

test('cart puts a quantity of a product sold in packs that is not whole packs in whole packs', async ({ page, request, backend }) => {
  const [product] = await findSewingMachines(request, { instock: '1' })
  backend.wholesale = true
  // put in the basket before the product was sold in packs
  backend.addBasket({ product: { ...product, ws_pack_only: true, pack_factor: 6 }, quantity: 7 })

  await page.goto('/cart/')
  const quantity = cartItem(page, product).getByRole('spinbutton')
  await expect(quantity).toHaveValue('12')
  await expect.poll(() => backend.basketItems).toEqual([{ product: product.id, quantity: 12 }])
  await page.waitForTimeout(1500)
  expect(backend.requestsTo('POST', /^baskets\/\d+\/update\/$/).map(({ body }) => body)).toEqual([{ product: product.id, quantity: 12 }])
})

test('a gift follows the quantity of its product into the order', async ({ page, request, backend }) => {
  const [product, gift] = await findSewingMachines(request, { instock: '1' })
  backend.addProducts(product, gift)
  backend.addGift(product, gift)
  backend.signIn({ name: 'Анна Иванова' })
  // the gift is bought as well, which is paid for
  backend.addBasket({ product, quantity: 2 }, { product: gift })

  await gotoHydrated(page, '/cart/')
  const given = cartItem(page, product).filter({ hasText: 'Подарок' })
  await expect(given.getByRole('link', { name: gift.title, exact: true })).toBeVisible()
  await expect(given).toContainText('x 2')
  await expect(cartItem(page, gift)).not.toContainText('Подарок')
  const total = page.locator('aside h3')
  await expect(total).toHaveText(rubles(product.cost * 2 + gift.cost))

  const quantity = cartItem(page, product).getByRole('spinbutton')
  await quantity.fill('3')
  await quantity.press('Enter')
  await expect(given).toContainText('x 3')
  await expect(total).toHaveText(rubles(product.cost * 3 + gift.cost))

  await page.locator('aside').getByRole('button', { name: 'Оформить заказ' }).click()
  await expect(page).toHaveURL(/\/checkout\/details\/\?order=\d+$/)
  const order = backend.lastOrder()
  expect(orderedItems(order)).toEqual([{ product: product.id, quantity: 3 }, { product: gift.id, quantity: 3 }, { product: gift.id, quantity: 1 }])
  expect(order?.total).toBe(product.cost * 3 + gift.cost)
  const lines = page.locator('aside').getByRole('heading', { name: gift.title, exact: true }).locator('..')
  await expect(lines).toHaveCount(2)
  await expect(lines.first()).toHaveText(/0\sруб\s*x 3$/)
  await expect(lines.last()).toHaveText(rubles(gift.cost))
})
