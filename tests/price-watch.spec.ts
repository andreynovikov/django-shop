import { Page } from '@playwright/test'

import type { ProductInfo } from '@/lib/types'

import { findSewingMachines } from './api'
import { NO_PRODUCT } from './fake-backend'
import { test, expect, accountLink, gotoHydrated, loginWithCode, rubles } from './fixtures'
import { focusPhone, typePhone } from './phone'

const DAY = 24 * 60 * 60 * 1000

const inDays = (days: number) => new Date(Date.now() + days * DAY)
  .toLocaleDateString('ru', { day: 'numeric', month: 'long', year: 'numeric' })

// Days from now to the end of a watch
const daysLeft = ({ expires }: { expires: string }) => Math.round((Date.parse(expires) - Date.now()) / DAY)

// a toast is a dialog too, though not a modal one
const dialog = (page: Page) => page.getByRole('dialog').and(page.locator(':not([aria-modal=false])'))

const toast = (page: Page, text: string) => page.getByRole('region', { name: 'Уведомления' }).getByText(text)

async function openDialog(page: Page, product: ProductInfo) {
  await gotoHydrated(page, `/products/${product.code}/`)
  await page.getByRole('button', { name: 'Хочу дешевле' }).click()
  await expect(dialog(page)).toBeVisible()
}

test('signed in user watches the price of a product', async ({ page, request, backend }) => {
  const [product] = await findSewingMachines(request)
  backend.signIn({ email: 'anna@example.com' })

  await openDialog(page, product)
  await expect(dialog(page)).toContainText(/СМС на номер \+7.*916.*123.*45.*67 и письмо на anna@example\.com/)
  await expect(dialog(page).getByRole('radio')).toHaveCount(4)
  await expect(dialog(page).getByRole('radio', { name: '1 месяц' })).toBeChecked()
  await dialog(page).getByRole('radio', { name: '3 месяца' }).check()
  await dialog(page).getByRole('button', { name: 'Сообщить о снижении цены' }).click()

  await expect(toast(page, 'Мы сообщим Вам, когда цена снизится')).toBeVisible()
  await expect(dialog(page)).toBeHidden()
  expect(backend.requestsTo('POST', 'pricewatches/add/').map(({ body }) => body)).toEqual([{ product: product.id, period: '3months' }])
  expect(backend.watches.map(watch => [watch.product.id, watch.cost, daysLeft(watch)])).toEqual([[product.id, product.cost, 91]])

  // the dialog of a product already watched prolongs it
  await page.getByRole('button', { name: 'Хочу дешевле' }).click()
  await expect(dialog(page)).toContainText(`до ${inDays(91)}`)
  await dialog(page).getByRole('radio', { name: '2 недели' }).check()
  await dialog(page).getByRole('button', { name: 'Продлить' }).click()
  await expect(toast(page, 'Срок продлён')).toBeVisible()
  await expect(dialog(page)).toBeHidden()
  expect(backend.watches.map(daysLeft)).toEqual([105])
})

test('visitor signs in in the dialog and goes on to the period', async ({ page, request, backend }) => {
  const [product] = await findSewingMachines(request)
  const user = backend.addUser()

  await openDialog(page, product)
  await expect(dialog(page)).toContainText('Войдите или зарегистрируйтесь')
  await loginWithCode(page, backend, user.phone)

  await dialog(page).getByRole('radio', { name: 'полгода' }).check()
  // nothing is said of mail to a user without an address
  await expect(dialog(page)).not.toContainText('письм')
  await dialog(page).getByRole('button', { name: 'Сообщить о снижении цены' }).click()
  await expect(dialog(page)).toBeHidden()
  await expect(page).toHaveURL(`/products/${product.code}/`)
  expect(backend.watches.map(watch => [watch.user, watch.product.id, daysLeft(watch)])).toEqual([[user.id, product.id, 183]])
})

test('visitor registers in the dialog and goes on to the period', async ({ page, request, backend }) => {
  const [product] = await findSewingMachines(request)

  await openDialog(page, product)
  await dialog(page).getByRole('tab', { name: 'Регистрация' }).click()
  const phone = dialog(page).getByRole('textbox', { name: 'Укажите номер мобильного телефона:' })
  await focusPhone(phone)
  await typePhone(phone, '9161234567')
  await dialog(page).getByRole('textbox', { name: 'Адрес электронной почты:' }).fill('anna@example.com')
  await dialog(page).getByRole('textbox', { name: 'Фамилия Имя Отчество:' }).fill('Анна Иванова')
  await dialog(page).getByRole('checkbox').check()
  await dialog(page).getByRole('button', { name: 'Зарегистрироваться' }).click()
  const code = dialog(page).getByPlaceholder('Код из смс')
  await expect(code).toBeVisible()
  await code.fill(backend.lastSmsCode('+79161234567')!)
  await dialog(page).getByRole('button', { name: 'Подтвердить' }).click()

  // the backend writes only to a confirmed address, so the user is told how to confirm it
  await expect(dialog(page)).toContainText('Чтобы получать и письма, подтвердите адрес anna@example.com')
  await expect(dialog(page)).not.toContainText('и письмо на')
  await dialog(page).getByRole('button', { name: 'Сообщить о снижении цены' }).click()
  await expect(dialog(page)).toBeHidden()
  expect(backend.watches.map(watch => [watch.product.id, daysLeft(watch)])).toEqual([[product.id, 30]])
})

test('account made at checkout proves its phone first', async ({ page, request, backend }) => {
  const [product] = await findSewingMachines(request)
  const user = backend.signIn({ phone_verified: false })

  await openDialog(page, product)
  await expect(dialog(page)).toContainText('Подтвердите свой телефон')
  await expect(dialog(page).getByRole('radio')).toHaveCount(0)
  await loginWithCode(page, backend, user.phone)
  await dialog(page).getByRole('button', { name: 'Сообщить о снижении цены' }).click()
  await expect(dialog(page)).toBeHidden()
  expect(backend.watches).toHaveLength(1)
})

test('refused watch tells why in the dialog', async ({ page, request, backend }) => {
  const [product] = await findSewingMachines(request)
  backend.signIn()
  backend.failNext('POST', 'pricewatches/add/', { status: 400, body: { product: [NO_PRODUCT] } })

  await openDialog(page, product)
  const save = dialog(page).getByRole('button', { name: 'Сообщить о снижении цены' })
  await save.click()
  await expect(dialog(page)).toContainText(NO_PRODUCT)
  await save.click()
  await expect(dialog(page)).toBeHidden()
  expect(backend.watches).toHaveLength(1)
})

test('user prolongs and removes watches in the account', async ({ page, request, backend }) => {
  const [first, second] = await findSewingMachines(request)
  backend.signIn()
  backend.addPriceWatch(first, { days: 5, cost: first.cost + 1000 })
  backend.addPriceWatch(second)

  await gotoHydrated(page, '/user/watches/')
  await expect(page).toHaveTitle(/Хочу дешевле/)
  await expect(page.getByRole('heading', { level: 1, name: 'Хочу дешевле' })).toBeVisible()
  const watch = (product: ProductInfo) => page.locator('section div')
    .filter({ has: page.getByRole('heading', { name: product.title, exact: true }) })
    .filter({ has: page.getByRole('button', { name: 'Удалить' }) }).last()
  await expect(watch(first)).toContainText(rubles(first.cost))
  await expect(watch(first)).toContainText(rubles(first.cost + 1000))
  await expect(watch(first)).toContainText(`до ${inDays(5)}`)

  await watch(first).getByRole('button', { name: 'Продлить' }).click()
  await expect(dialog(page)).toContainText(first.title)
  await dialog(page).getByRole('radio', { name: '2 недели' }).check()
  await dialog(page).getByRole('button', { name: 'Продлить' }).click()
  await expect(dialog(page)).toBeHidden()
  await expect(watch(first)).toContainText(`до ${inDays(19)}`)

  await watch(first).getByRole('button', { name: 'Удалить' }).click()
  await expect(watch(first)).toHaveCount(0)
  await expect(watch(second)).toBeVisible()
  await watch(second).getByRole('button', { name: 'Удалить' }).click()
  await expect(page.getByText('Здесь появятся товары, за ценой которых Вы следите')).toBeVisible()
  expect(backend.watches).toEqual([])
})

test('visitor is sent to the login page and back to the watches', async ({ page, request, backend }) => {
  // the dev server compiles the login page on its first visit
  test.slow()
  const [product] = await findSewingMachines(request)
  const user = backend.addUser()
  backend.addPriceWatch(product, { user })

  await page.goto('/user/watches/')
  await expect(page).toHaveURL(/\/login\/\?callbackUrl=/)
  await loginWithCode(page, backend, user.phone)
  await expect(page).toHaveURL('/user/watches/', { timeout: 30_000 })
  await expect(page.getByRole('heading', { name: product.title, exact: true })).toBeVisible()
})

test('account menu leads to the watches and counts them', async ({ page, request, backend, isMobile }) => {
  const [product] = await findSewingMachines(request)
  backend.signIn()
  backend.addPriceWatch(product)

  await gotoHydrated(page, '/user/profile/')
  // below the lg breakpoint the account menu is collapsed
  if (isMobile)
    await page.getByRole('button', { name: 'Личный кабинет' }).click()
  const link = page.locator('aside').getByRole('link', { name: 'Хочу дешевле' })
  await expect(link).toContainText('1')
  await link.click()
  await expect(page).toHaveURL('/user/watches/')
  await expect(page.getByRole('heading', { name: product.title, exact: true })).toBeVisible()
})

test('topbar menu leads to the watches', async ({ page, backend, isMobile }) => {
  test.skip(isMobile, 'The menu opens on hover')
  backend.signIn()

  await gotoHydrated(page, '/cart/')
  await accountLink(page).hover()
  await page.getByRole('link', { name: 'Хочу дешевле' }).click()
  await expect(page).toHaveURL('/user/watches/')
})

test('ordered product is no longer watched', async ({ page, request, backend }) => {
  test.slow()
  const [product] = await findSewingMachines(request, { instock: '1' })
  backend.signIn()
  backend.addPriceWatch(product)
  backend.addBasket({ product })

  // the cart is reached from the watches within the page, so their list is in the cache when the order is made
  await gotoHydrated(page, '/user/watches/')
  await expect(page.getByRole('heading', { name: product.title, exact: true })).toBeVisible()
  await page.getByRole('link', { name: 'Корзина', exact: true }).click()
  await expect(page).toHaveURL('/cart/')
  await page.locator('aside').getByRole('button', { name: 'Оформить заказ' }).click()
  await expect(page).toHaveURL(/\/checkout\/details\//)
  expect(backend.watches).toEqual([])

  // the account shows the watches left, not the list loaded before the order
  await accountLink(page).click()
  await expect(page).toHaveURL('/user/orders/')
  await expect.poll(() => backend.requestsTo('GET', 'pricewatches/').length).toBeGreaterThan(1)
})
