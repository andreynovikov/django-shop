import { cache } from 'react'
import { Metadata } from 'next'
import Image from 'next/image'
import { notFound } from 'next/navigation'

import { pageContentWrapper } from '@/components/layout/page-content-wrapper'
import PageSelector from '@/components/page-selector'
import ProductCard from '@/components/product/card'

import { HttpError, loadSalesAction, loadSalesActionProducts, loadSalesActions } from '@/lib/queries'
import { parsePageParam } from '@/lib/pagination'
import { contentClass } from '@/components/ui/content'

// Catches the changes that revalidation by cache tags misses (lib/queries/cache-tags.ts)
export const revalidate = 86400

// Shared by generateMetadata and the page, so the action is fetched once per render
const getAction = cache(async (slug: string) => {
  try {
    return await loadSalesAction(slug)
  } catch (err) {
    if (err instanceof HttpError && err.status === 404)
      notFound()
    throw err
  }
})

async function getProducts(slug: string, page: number) {
  try {
    return await loadSalesActionProducts(slug, page)
  } catch (err) {
    // backend returns 404 for pages beyond the last one
    if (err instanceof HttpError && err.status === 404)
      notFound()
    throw err
  }
}

export async function generateMetadata({ params }: PageProps<'/actions/[slug]/[[...page]]'>): Promise<Metadata> {
  const { slug, page } = await params
  const currentPage = parsePageParam(page, `/actions/${slug}/`)
  const action = await getAction(slug)
  return { title: currentPage > 1 ? `${action.name}, страница ${currentPage}` : action.name }
}

export default async function SalesActionPage({ params }: PageProps<'/actions/[slug]/[[...page]]'>) {
  const { slug, page } = await params
  const pathname = `/actions/${slug}/`
  const currentPage = parsePageParam(page, pathname)
  const action = await getAction(slug)
  // without products there are no pages beyond the first one
  if (!action.show_products && currentPage > 1)
    notFound()
  const products = action.show_products ? await getProducts(slug, currentPage) : undefined

  return pageContentWrapper({
    title: action.name,
    breadcrumbs: [{ label: 'Все акции', href: '/actions/' }],
    children: (
      <div className="container mb-2 py-12 md:mb-6">
        {action.image !== undefined && (
          <Image
            className="mb-12 block h-auto max-w-full"
            src={action.image}
            width={action.image_width}
            height={action.image_height}
            // the container; a narrower banner keeps its width
            sizes="(min-width: 1280px) 1230px, calc(100vw - 30px)"
            alt={action.name}
            preload />
        )}
        {action.description && <div className={contentClass()} dangerouslySetInnerHTML={{ __html: action.description }}></div>}
        {products !== undefined && (
          <>
            <div className="grid gap-x-4 pt-2 sm:grid-cols-2 md:grid-cols-3 lg:grid-cols-4" itemScope itemType="http://schema.org/OfferCatalog">
              <meta itemProp="name" content={action.name} />
              {products.results.map((product, index) => (
                <div className="mb-6" key={product.id}>
                  <ProductCard product={product} gtmList={`Рекламная акция ${action.name}`} gtmPosition={index} />
                  <hr className="sm:hidden" />
                </div>
              ))}
            </div>
            {products.totalPages > 1 && (
              <>
                <hr className="my-4" />
                <PageSelector
                  pathname={pathname}
                  pageInPath
                  totalPages={products.totalPages}
                  currentPage={products.currentPage} />
              </>
            )}
          </>
        )}
      </div>
    )
  })
}

export async function generateStaticParams() {
  // Pre-rendered only by a production build, not in dev or CI's PLAYWRIGHT_TEST build, where each page is rendered
  // on its first visit
  if (process.env.NODE_ENV !== 'production' || process.env.PLAYWRIGHT_TEST === 'true')
    return []

  const actions = await loadSalesActions()
  return actions.map(action => ({ slug: action.slug, page: [] }))
}
