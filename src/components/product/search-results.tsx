'use client'

import { ParsedUrlQuery } from 'querystring'
import { ReadonlyURLSearchParams, useSearchParams } from 'next/navigation'
import { useQuery, keepPreviousData } from '@tanstack/react-query'
import { useQueryStates, parseAsString, parseAsInteger } from 'nuqs'

import { pageContentWrapper } from '@/components/layout/page-content-wrapper'
import ProductCard from '@/components/product/card'
import SearchPages, { shownPages } from '@/components/product/search-pages'
import PageSelector, { SmallPageSelector } from '@/components/page-selector'
import { LoadError } from '@/components/load-error'
import { PageLoading } from '@/components/loading'

import { productKeys, loadProducts } from '@/lib/queries'
import { searchFilters } from '@/lib/catalog'
import { useCatalog } from '@/lib/catalog/hooks'
import rupluralize from '@/lib/rupluralize'

const pathname = '/search/'
const pageSize = 24
const ordering = '' // the backend orders found products by relevance

// The page selector takes the query as an object, a repeated key as an array
function convertSearchParams(searchParams: ReadonlyURLSearchParams): ParsedUrlQuery {
  const query: ParsedUrlQuery = {}
  searchParams.forEach((value, key) => {
    const existing = query[key]
    query[key] = existing === undefined ? value : Array.isArray(existing) ? [...existing, value] : [existing, value]
  })
  return query
}

const searchParams = {
  text: parseAsString,
  page: parseAsInteger.withDefault(1),
}

const searchTitle = (text: string | null) => text ? `Поиск: ${text}` : 'Поиск'

// Shown while search params are not available, i.e. in the statically rendered page
export function SearchResultsLoading() {
  return pageContentWrapper({
    title: searchTitle(null),
    children: <PageLoading />,
  })
}

// Products are searched on the backend in the browser, so reading search params needs a Suspense boundary
export default function SearchResults() {
  const [{ text, page }] = useQueryStates(searchParams)
  const query = convertSearchParams(useSearchParams())

  // the cart's link back to the catalog leads to these results
  useCatalog()

  const filters = { ...searchFilters, text }
  const { data: products, error, refetch } = useQuery({
    queryKey: productKeys.list(page, pageSize, filters, ordering),
    queryFn: () => loadProducts(page, pageSize, filters, ordering),
    placeholderData: keepPreviousData
  })

  const pages = shownPages(products?.pages)

  let content
  if (products !== undefined) {
    content = (
      <>
        <div className="px-3 pb-4">
          <div className="flex items-center justify-between">
            <div>
              {products.count > 0 && (
                <span className="whitespace-nowrap">
                  {rupluralize(products.count, ['Найден', 'Найдены', 'Найдены'])}
                  {' '}{products.count}{' '}
                  {rupluralize(products.count, ['товар', 'товара', 'товаров'])}
                </span>
              )}
            </div>
            {products.totalPages > 1 && (
              <SmallPageSelector
                pathname={pathname}
                query={query}
                totalPages={products.totalPages}
                currentPage={products.currentPage} />
            )}
          </div>
        </div>

        {pages && <div className="px-3"><SearchPages pages={pages} /></div>}

        {products.count > 0 ? (
          <div className="flex flex-wrap justify-between py-2" style={{ gap: "20px" }} itemScope itemType="http://schema.org/OfferCatalog">
            <meta itemProp="name" content="Результаты поиска" />
            {products.results.map((product, index) => (
              <ProductCard product={product} key={product.id} gtmList="Результаты поиска" gtmPosition={index} />
            ))}
          </div>
        ) : pages ? (
          <div className="mb-6 px-3 text-muted">Товаров по этому запросу не нашлось.</div>
        ) : (
          <div className="my-6 text-xl font-light">Ничего не найдено</div>
        )}

        {products.totalPages > 1 && (
          <>
            <hr className="my-4" />
            <PageSelector
              pathname={pathname}
              query={query}
              totalPages={products.totalPages}
              currentPage={products.currentPage} />
          </>
        )}
      </>
    )
  } else if (error) {
    content = (
      <div className="mb-2 px-3 pb-12 md:mb-6">
        <LoadError error={error} retry={() => refetch()} className="my-6" />
      </div>
    )
  } else {
    content = <PageLoading />
  }

  // what the backend made of the text: typing errors corrected, or the closest products when none is just what it says
  const notice = products?.correction ? `Показаны результаты по запросу «${products.correction}»`
    : products?.partial ? 'Точно таких товаров не нашлось, показаны похожие' : undefined

  return pageContentWrapper({
    title: searchTitle(text),
    titleAddon: notice && <p className="mb-4" role="status">{notice}</p>,
    children: content,
  })
}
