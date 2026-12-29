import { cache } from 'react'
import { Metadata } from 'next'
import Link from 'next/link'
import { notFound } from 'next/navigation'

import { pageContentWrapper } from '@/components/layout/page-content-wrapper'
import CurrentCatalog from '@/components/current-catalog'
import StickySidebar from '@/components/category/sticky-sidebar'
import { productImageSizes } from '@/components/product/card'
import { CategoryFilters, CategoryProducts, CategoryProductsProvider, type CategoryProductsQuery } from '@/components/category/products'
import { cardClass } from '@/components/ui/card'
import { advertClass, contentClass } from '@/components/ui/content'
import { widgetLinkClass, widgetListItemClass, widgetTitleClass } from '@/components/ui/widget'

import { HttpError, loadAdverts, loadCategories, loadCategory, loadCurrentSite, loadProducts } from '@/lib/queries'
import { baseFilters } from '@/lib/catalog'
import { parsePageParam } from '@/lib/pagination'
import { Category, CategoryTreeItem, ProductInfo } from '@/lib/types'

// Catches the changes that revalidation by cache tags misses (lib/queries/cache-tags.ts)
export const revalidate = 3600

// following pages are loaded as the user scrolls, robots follow the page links
const pageSize = 48
const defaultOrder = 'title'

const categoryPathname = (path: string[]) => `/catalog/${path.join('/')}/`

// Following pages have their number as the last path segment
function parsePath(segments: string[]) {
  const last = segments[segments.length - 1]
  if (segments.length > 1 && /^\d+$/.test(last)) {
    const path = segments.slice(0, -1)
    return { path, currentPage: parsePageParam([last], categoryPathname(path)) }
  }
  return { path: segments, currentPage: 1 }
}

const categoryTitle = (category: Category) =>
  category.subname ? `${category.name} - ${category.subname}` : category.name

// Shared by generateMetadata and the page, so the category is fetched once per render.
// The path is joined because cache() compares arguments by identity.
const getCategory = cache(async (uri: string) => {
  try {
    return await loadCategory(uri.split('/'))
  } catch (err) {
    if (err instanceof HttpError && err.status === 404)
      notFound()
    throw err
  }
})

const getSite = cache(loadCurrentSite)

async function getProducts(...args: Parameters<typeof loadProducts>) {
  try {
    return await loadProducts(...args)
  } catch (err) {
    // backend returns 404 for pages beyond the last one
    if (err instanceof HttpError && err.status === 404)
      notFound()
    throw err
  }
}

const subcategoryProducts = 4
const randomProducts = 16
// the most a list of products gives at once
const maxPageSize = 1000

function pickRandom<T>(items: T[], count: number) {
  const picked = [...items]
  // the first count items of a Fisher–Yates shuffle
  for (let i = 0; i < Math.min(count, picked.length - 1); i++) {
    const j = i + Math.floor(Math.random() * (picked.length - i))
    ;[picked[i], picked[j]] = [picked[j], picked[i]]
  }
  return picked.slice(0, count)
}

function uniqueProducts(products: ProductInfo[]) {
  const ids = new Set<number>()
  return products.filter(({ id }) => !ids.has(id) && ids.add(id))
}

// A category without products of its own, one that groups its subcategories, shows the first that finds any of:
// the recommended products of its whole tree, the first few products of each subcategory in its own order, some
// products of its tree picked at random. The tree's products are tagged category-tree:<id> by the first request,
// so a change of any of them renders the page again, with another random pick.
async function loadFallbackProducts(category: Category, path: string[], order: string): Promise<ProductInfo[]> {
  const recommended = await loadProducts(null, pageSize, { ...baseFilters, in_category: [category.id], recomended: true }, order)
  if (recommended.results.length > 0)
    return recommended.results

  const subcategoryLists = await Promise.all((category.children ?? []).map(async (child) => {
    const subcategory = await loadCategory([...path, child.slug])
    const list = await loadProducts(null, subcategoryProducts, { ...baseFilters, categories: child.id }, subcategory.product_order || defaultOrder)
    return list.results
  }))
  const subcategoryTops = uniqueProducts(subcategoryLists.flat())
  if (subcategoryTops.length > 0)
    return subcategoryTops

  // the pick is made among the first products by id of a larger tree
  const tree = await loadProducts(null, maxPageSize, { ...baseFilters, in_category: [category.id] }, 'id', ['id'])
  if (tree.results.length === 0)
    return []
  const picked = await loadProducts(null, randomProducts, { ...baseFilters, id: pickRandom(tree.results, randomProducts).map(({ id }) => id) }, order)
  return picked.results
}

export async function generateMetadata({ params }: PageProps<'/catalog/[...path]'>): Promise<Metadata> {
  const { path: segments } = await params
  const { path, currentPage } = parsePath(segments)
  const [category, site] = await Promise.all([getCategory(path.join('/')), getSite()])

  const title = category.seotitle ? category.seotitle : categoryTitle(category)

  return {
    title: currentPage > 1 ? `${title}, страница ${currentPage}` : title,
    description: category.seodescr ?
      category.seodescr :
      [...category.path.breadcrumbs].reverse().map(({ name }) => name).concat(site.title).join(' - '),
    alternates: {
      canonical: site.url_prefix + categoryPathname(path) + (currentPage > 1 ? `${currentPage}/` : ''),
    },
  }
}

function SubcategoryLinks({ path, subcategories, compact = false }: { path: string[], subcategories: CategoryTreeItem[], compact?: boolean }) {
  return (
    <ul>
      {subcategories.map((subcategory, index) => (
        <li className={`${widgetListItemClass} ${!compact && index > 0 ? "pt-2" : ""}`} key={subcategory.id}>
          <Link className={widgetLinkClass()} href={categoryPathname([...path, subcategory.slug])}>
            <span className="font-medium">{subcategory.name}</span>
            {subcategory.subname && <><br />{subcategory.subname}</>}
          </Link>
        </li>
      ))}
    </ul>
  )
}

export default async function CategoryPage({ params }: PageProps<'/catalog/[...path]'>) {
  const { path: segments } = await params
  const { path, currentPage } = parsePath(segments)
  const category = await getCategory(path.join('/'))

  const query: CategoryProductsQuery = {
    categoryId: category.id,
    filters: { ...baseFilters, categories: category.id },
    order: category.product_order || defaultOrder,
    page: currentPage,
    pageSize,
  }
  const [products, adverts] = await Promise.all([
    getProducts(query.page, query.pageSize, query.filters, query.order),
    loadAdverts(['categories'], category.id),
  ])
  // its only page is the first one, the following ones are not found
  const fallback = products.count === 0 ? await loadFallbackProducts(category, path, query.order) : undefined

  const subcategories = category.children?.length ? category.children : undefined
  const filters = category.filters?.length ? category.filters : undefined
  const hasSidebar = subcategories !== undefined || filters !== undefined
  // the sidebar takes a column from lg up, leaving room for two products in a row
  const gridClassName = `sm:grid-cols-2 md:grid-cols-3 ${hasSidebar ? "lg:grid-cols-2" : "lg:grid-cols-4"}`
  const imageSizes = hasSidebar ? productImageSizes.sidebar : productImageSizes.wide

  const breadcrumbs = [
    { label: 'Каталог', href: '/catalog/' },
    // the category itself is the page title
    ...category.path.breadcrumbs.slice(0, -1).map((breadcrumb, index, parents) => ({
      label: breadcrumb.name,
      href: categoryPathname(parents.slice(0, index + 1).map(({ slug }) => slug)),
    })),
  ]

  return pageContentWrapper({
    title: categoryTitle(category),
    breadcrumbs,
    dark: true,
    children: (
      <div className="container mb-2 py-12 md:mb-6">
        <CurrentCatalog />
        <CategoryProductsProvider query={query} pathname={categoryPathname(path)} initialProducts={products} fallback={fallback}>
          <div className={`grid gap-x-7.5 ${hasSidebar ? "lg:grid-cols-3" : ""}`}>
            {hasSidebar && (
              <StickySidebar>
                {subcategories && (
                  <div className={`hidden w-full max-w-[22rem] rounded-lg bg-white py-1 shadow-lg lg:block ${filters ? "mb-6" : ""}`}>
                    <div className="px-6 py-7.5 lg:px-7.5">
                      <h3 className={widgetTitleClass}>Категории</h3>
                      <SubcategoryLinks path={path} subcategories={subcategories} />
                    </div>
                  </div>
                )}
                {filters && <CategoryFilters filters={filters} />}
              </StickySidebar>
            )}
            <section className={`min-w-0 ${hasSidebar ? "lg:col-span-2" : ""}`} itemScope itemType="http://schema.org/OfferCatalog">
              <meta itemProp="name" content={category.name} />

              {(category.article && currentPage === 1) && (
                <div className={`${cardClass} mb-7.5`}>
                  <div className={`${contentClass()} px-6 py-5`} dangerouslySetInnerHTML={{ __html: category.article }} itemProp="description"></div>
                </div>
              )}

              {subcategories && (
                <div className={`${cardClass} mb-7.5 lg:hidden`}>
                  <div className="px-6 py-5">
                    <h5 className="mb-3 text-h5">Категории</h5>
                    <SubcategoryLinks path={path} subcategories={subcategories} compact />
                  </div>
                </div>
              )}

              <CategoryProducts categoryName={category.name} gridClassName={gridClassName} imageSizes={imageSizes} seoArticle={currentPage === 1 ? category.seoarticle : undefined}>
                {adverts.map(advert => (
                  <div className="mb-6" key={advert.id}>
                    <div className={`${cardClass} ${advertClass} h-full overflow-hidden`} dangerouslySetInnerHTML={{ __html: advert.content }} />
                    <hr className="sm:hidden" />
                  </div>
                ))}
              </CategoryProducts>
            </section>
          </div>
        </CategoryProductsProvider>
      </div>
    )
  })
}

export async function generateStaticParams() {
  // Pre-rendered only by a production build, not in dev or CI's PLAYWRIGHT_TEST build, where each page is rendered
  // on its first visit
  if (process.env.NODE_ENV !== 'production' || process.env.PLAYWRIGHT_TEST === 'true')
    return []

  const collectPaths = (categories: CategoryTreeItem[], parent: string[]): string[][] =>
    categories.flatMap((category) => {
      const path = [...parent, category.slug]
      return [path, ...collectPaths(category.children ?? [], path)]
    })

  return collectPaths(await loadCategories(), []).map((path) => ({ path }))
}
