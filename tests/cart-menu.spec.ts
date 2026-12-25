import { Locator, Page } from '@playwright/test'

import type { ProductInfo } from '@/lib/types'

import { findSewingMachines } from './api'
import { ORDER_FAILED } from './fake-backend'
import { test, expect, accountLink, gotoHydrated, openTopbarMenu, rubles } from './fixtures'

// The menu of the topbar's cart (components/cart/notice.tsx), on a page that has no cart of its own
test.skip(({ isMobile }) => isMobile, 'The menu opens on hover from the lg breakpoint')

const cartLink = (page: Page) => page.getByRole('link', { name: 'Корзина', exact: true })

const productLink = (menu: Locator, product: ProductInfo) => menu.getByRole('heading', { name: product.title, exact: true }).getByRole('link')

// The innermost box that has both the product's title and its remove button, which is hidden until the product is hovered
const menuItem = (menu: Locator, product: ProductInfo) => menu.locator('div')
  .filter({ has: menu.page().getByRole('heading', { name: product.title, exact: true }) })
  .filter({ has: menu.page().getByLabel('Удалить') })
  .last()

let product: ProductInfo
let other: ProductInfo

test.beforeEach(async ({ request, backend }) => {
  [product, other] = await findSewingMachines(request, { instock: '1' })
  backend.addProducts(product, other)
})

test('cart menu lists the products and leads to them and to the cart', async ({ page, backend }) => {
  backend.addBasket({ product, quantity: 2 }, { product: { ...other, instock: 0 } })
  await gotoHydrated(page, '/favorites/')
  await expect(cartLink(page)).toHaveText('3')

  const menu = await openTopbarMenu(cartLink(page))
  await expect(menuItem(menu, product)).toContainText(rubles(product.cost))
  await expect(menuItem(menu, product)).toContainText('x 2')
  await expect(menuItem(menu, product)).not.toContainText('нет в наличии')
  await expect(menuItem(menu, other)).toContainText(rubles(other.cost))
  await expect(menuItem(menu, other)).toContainText('x 1')
  await expect(menuItem(menu, other)).toContainText('нет в наличии')
  await expect(menu.getByText('Всего:').locator('..')).toContainText(rubles(product.cost * 2 + other.cost))
  await expect(productLink(menu, product)).toHaveAttribute('href', `/products/${product.code}/`)

  await menu.getByRole('link', { name: 'Открыть корзину' }).click()
  await expect(page).toHaveURL('/cart/')
})

test('cart menu names the gifts of a product', async ({ page, backend }) => {
  backend.addGift(product, other)
  backend.addBasket({ product, quantity: 2 })
  await gotoHydrated(page, '/favorites/')
  await expect(cartLink(page)).toHaveText('2') // without the gifts
  const menu = await openTopbarMenu(cartLink(page))
  await expect(menuItem(menu, product)).toContainText(`Подарок:${other.title} x 2`)
  await expect(menu.getByText('Всего:').locator('..')).toContainText(rubles(product.cost * 2))
})

test('products are removed in the cart menu', async ({ page, backend }) => {
  backend.addBasket({ product, quantity: 2 }, { product: other })
  await gotoHydrated(page, '/favorites/')
  const menu = await openTopbarMenu(cartLink(page))

  // The button is shown on the hovered product only. The product slides aside for it, and the next one does so by itself
  // as it gets under the pointer, so Playwright may not scroll the page on its retries, see openTopbarMenu().
  const removeButton = (item: ProductInfo) => menuItem(menu, item).getByLabel('Удалить')
  const remove = async (item: ProductInfo) => {
    await menuItem(menu, item).hover({ scroll: 'none' })
    await removeButton(item).click({ scroll: 'none' })
  }
  await expect(removeButton(product)).toBeHidden()
  await menuItem(menu, product).hover({ scroll: 'none' })
  await expect(removeButton(product)).toBeVisible()
  await expect(removeButton(other)).toBeHidden()
  await remove(product)

  await expect(productLink(menu, product)).toHaveCount(0)
  await expect(cartLink(page)).toHaveText('1')
  await expect(menu.getByText('Всего:').locator('..')).toContainText(rubles(other.cost))
  expect(backend.basketItems).toEqual([{ product: other.id, quantity: 1 }])

  // without products there is neither the menu nor the link
  await remove(other)
  await expect(page.getByRole('banner').getByText('Корзина').locator('..')).toHaveText('Корзинапуста')
  await expect(cartLink(page)).toHaveCount(0)
  await expect(menu).toHaveCount(0)
  expect(backend.basketItems).toEqual([])
})

test('signed in buyer orders from the cart menu', async ({ page, backend }) => {
  // the dev server compiles the checkout on its first visit
  test.slow()
  backend.signIn({ name: 'Анна Иванова' })
  backend.addBasket({ product, quantity: 2 })
  // the checkout retries a server error once
  backend.failNext('POST', 'orders/', { status: 500, body: { detail: ORDER_FAILED } }, 2)
  await gotoHydrated(page, '/favorites/')
  await expect(accountLink(page)).toBeVisible()

  const menu = await openTopbarMenu(cartLink(page))
  const order = menu.getByRole('button', { name: 'Оформить заказ' })
  await order.click()
  await expect(page.getByLabel('Уведомления').getByText('Заказ не оформлен')).toBeVisible()
  await expect(page.getByLabel('Уведомления').getByText(ORDER_FAILED)).toBeVisible()
  expect(backend.lastOrder()).toBeUndefined()
  expect(backend.basketItems).toEqual([{ product: product.id, quantity: 2 }])

  // the next try goes through
  await order.click()
  await expect(page).toHaveURL(/\/checkout\/details\/\?order=\d+$/)
  expect(backend.lastOrder()?.items.map(({ product, quantity }) => ({ product: product.id, quantity })))
    .toEqual([{ product: product.id, quantity: 2 }])
  await expect(cartLink(page)).toHaveCount(0)
})

test('anonymous visitor goes from the cart menu to the cart to order', async ({ page, backend }) => {
  backend.addBasket({ product })
  await gotoHydrated(page, '/favorites/')

  const menu = await openTopbarMenu(cartLink(page))
  await menu.getByRole('button', { name: 'Оформить заказ' }).click()

  // the cart has the sign-in form
  await expect(page).toHaveURL('/cart/')
  await expect(page.getByRole('textbox', { name: 'Для продолжения укажите номер мобильного телефона:' })).toBeVisible()
  expect(backend.requestsTo('POST', 'orders/')).toEqual([])
  expect(backend.basketItems).toEqual([{ product: product.id, quantity: 1 }])
})
