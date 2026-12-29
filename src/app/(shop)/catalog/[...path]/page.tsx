import { cache } from 'react'
import { Metadata } from 'next'
import Link from 'next/link'
import { notFound } from 'next/navigation'

import { pageContentWrapper } from '@/components/layout/page-content-wrapper'
import CurrentCatalog from '@/components/current-catalog'
import CategoryProducts, { type CategoryProductsQuery } from '@/components/category/products'

import { baseFilters } from '@/lib/catalog'
import { HttpError, loadCategories, loadCategory, loadCurrentSite, loadProducts } from '@/lib/queries'
import { parsePageParam } from '@/lib/pagination'
import { Category, CategoryTreeItem } from '@/lib/types'

// Catches the changes that revalidation by cache tags misses (lib/queries/cache-tags.ts)
export const revalidate = 3600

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

// The backend also sends the promo image, it isn't in the shared type
type PromoCategory = Category & {
  promo_image?: string
  promo_image_width?: number
  promo_image_height?: number
}

// Shared by generateMetadata and the page, so the category is fetched once per render.
// The path is joined because cache() compares arguments by identity.
const getCategory = cache(async (uri: string) => {
  try {
    return await loadCategory(uri.split('/')) as PromoCategory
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

export async function generateMetadata({ params }: PageProps<'/catalog/[...path]'>): Promise<Metadata> {
  const { path: segments } = await params
  const { path, currentPage } = parsePath(segments)
  const [category, site] = await Promise.all([getCategory(path.join('/')), getSite()])

  const title = category.seotitle ? category.seotitle : category.name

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

export default async function CategoryPage({ params }: PageProps<'/catalog/[...path]'>) {
  const { path: segments } = await params
  const { path, currentPage } = parsePath(segments)
  const category = await getCategory(path.join('/'))

  const query: CategoryProductsQuery = {
    filters: { ...baseFilters, categories: category.id },
    order: category.product_order || defaultOrder,
    page: currentPage,
    pageSize,
  }
  const products = await getProducts(query.page, query.pageSize, query.filters, query.order)

  return pageContentWrapper({
    title: category.name,
    children: (
      <div className="flex flex-wrap justify-between py-2" style={{ gap: "20px" }}>
        <CurrentCatalog />
        {category.promo_image && (
          <div>
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={category.promo_image} className="si-category-image" width={category.promo_image_width} height={category.promo_image_height} alt="" />
          </div>
        )}
        {category.children && (
          <ul className="si-category-list text-base sm:order-first">
            { /* TODO: filter hidden (here or in API) */}
            {category.children.map((subcategory) => (
              <li key={subcategory.id}>
                <Link href={categoryPathname([...path, subcategory.slug])}>
                  {subcategory.name}
                </Link>
              </li>
            ))}
          </ul>
        )}
        <CategoryProducts categoryName={category.name} pathname={categoryPathname(path)} query={query} initialProducts={products} seoArticle={currentPage === 1 ? category.seoarticle : undefined} />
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
