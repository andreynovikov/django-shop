import type { PaginatedResult, ProductInfo } from '@/lib/types'

import { findSewingMachines } from './api'
import { test, expect, gotoHydrated, loginWithCode } from './fixtures'

test('signed in user keeps products in favorites', async ({ page, request, backend }) => {
  const [product] = await findSewingMachines(request)
  backend.signIn()

  await gotoHydrated(page, `/products/${product.code}/`)
  await page.getByRole('button', { name: 'Отложить' }).click()
  await expect(page.getByRole('button', { name: 'В избранном' })).toBeVisible()
  expect(backend.favoriteIds).toEqual([product.id])

  // the favorites tool is in the topbar from the lg breakpoint, below it is in the handheld toolbar; only one is shown
  const favoritesLink = page.getByRole('link', { name: 'Избранное', exact: true })
  await expect(favoritesLink).toContainText('1')
  await favoritesLink.click()

  await expect(page).toHaveURL('/favorites/')
  await expect(page.getByRole('heading', { name: product.title, exact: true })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Войдите' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Удалить' }).click()
  await expect(page.getByText('Здесь появятся ваши отложенные товары')).toBeVisible()
  expect(backend.favoriteIds).toEqual([])
})

test('anonymous visitor keeps favorites after signing in', async ({ page, request, backend }) => {
  // the dev server compiles the login page on its first visit
  test.slow()
  const [product, other] = await findSewingMachines(request)
  const user = backend.addUser()
  backend.addFavorites([other], user)

  await gotoHydrated(page, `/products/${product.code}/`)
  await page.getByRole('button', { name: 'Отложить' }).click()
  await expect(page.getByRole('button', { name: 'В избранном' })).toBeVisible()
  expect(backend.favoriteIds).toEqual([product.id])

  // the favorites tool is in the topbar from the lg breakpoint, below it is in the handheld toolbar; only one is shown
  const favoritesLink = page.getByRole('link', { name: 'Избранное', exact: true })
  await expect(favoritesLink).toContainText('1')
  await favoritesLink.click()
  await expect(page).toHaveURL('/favorites/')
  await expect(page.getByRole('heading', { name: product.title, exact: true })).toBeVisible()

  // signing in adds them to the account's and comes back
  await page.getByRole('link', { name: 'Войдите' }).click()
  await loginWithCode(page, backend, user.phone)
  await expect(page).toHaveURL('/favorites/', { timeout: 30_000 })
  await expect(page.getByRole('heading', { name: other.title, exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: product.title, exact: true })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Войдите' })).toHaveCount(0)
  expect(backend.favoriteIds).toEqual([other.id, product.id])
})

test('old favorites address leads to the favorites page', async ({ page, request, backend }) => {
  const [product] = await findSewingMachines(request)
  backend.addFavorites([product])

  await page.goto('/user/favorites/')
  await expect(page).toHaveURL('/favorites/')
  await expect(page.getByRole('heading', { name: product.title, exact: true })).toBeVisible()
})

test('favorites page lists favorites on a direct visit', async ({ page, request, backend }) => {
  const [first, second] = await findSewingMachines(request)
  backend.signIn()
  backend.addFavorites([first, second])

  await page.goto('/favorites/')
  await expect(page.getByRole('heading', { name: first.title, exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: second.title, exact: true })).toBeVisible()
})

test('favorites page links a product with variations to its variants', async ({ page, request, backend }) => {
  const [first, second] = await findSewingMachines(request)
  backend.signIn()
  backend.addFavorites([first, second, { id: 999999999 }])  // the last one no longer comes back from the API
  // `variations` is the URL of the catalog page with the product's variants
  const variants = '/catalog/sewing_machines/'
  await page.route(/\/api\/v0\/products\/\?/, async route => {
    const response = await route.fetch()
    const data = await response.json() as PaginatedResult<ProductInfo>
    data.results = data.results.map(product => product.id === second.id ? { ...product, variations: variants } : product)
    await route.fulfill({ response, json: data })
  })

  await page.goto('/favorites/')
  await expect(page.getByRole('link', { name: 'Выбрать' })).toHaveAttribute('href', variants)
  await expect(page.getByRole('heading', { name: first.title, exact: true })).toBeVisible()
  // a border between the two products shown, none under the last
  await expect(page.locator('div.border-b')).toHaveCount(1)
})
