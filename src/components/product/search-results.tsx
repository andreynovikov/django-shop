'use client'

import { useMemo, useState } from 'react'
import { ParsedUrlQuery } from 'querystring'
import { ReadonlyURLSearchParams, useSearchParams } from 'next/navigation'
import { useQuery, keepPreviousData } from '@tanstack/react-query'
import { useQueryStates, parseAsString, parseAsInteger, parseAsNativeArrayOf } from 'nuqs'

import { pageContentWrapper } from '@/components/layout/page-content-wrapper'
import ProductCard, { productImageSizes } from '@/components/product/card'
import SearchPages, { shownPages } from '@/components/product/search-pages'
import MultipleChoiceFilter from '@/components/product/filters/multiple-choice-filter'
import PriceFilter from '@/components/product/filters/price-filter'
import PageSelector, { SmallPageSelector } from '@/components/page-selector'
import { LoadError } from '@/components/load-error'
import { PageLoading } from '@/components/loading'
import Offcanvas, { OffcanvasHeader, OffcanvasBody } from '@/components/ui/offcanvas'
import { checkClass, checkInputClass, checkLabelClass } from '@/components/ui/form'
import { handheldIconClass, handheldItemClass, handheldLabelClass } from '@/components/ui/handheld-toolbar'
import { widgetTitleClass } from '@/components/ui/widget'
import { IconAdjustmentsHorizontal } from '@tabler/icons-react'

import { productKeys, loadProducts } from '@/lib/queries'
import { searchFilters } from '@/lib/catalog'
import { productSearchParams } from '@/lib/search-params'
import { useToolbar } from '@/lib/toolbar'
import { useCatalog } from '@/lib/catalog/hooks'
import rupluralize from '@/lib/rupluralize'

const pathname = '/search/'
const pageSize = 15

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
  cost: productSearchParams.cost,
  manufacturer: parseAsNativeArrayOf(parseAsInteger),
  instock: productSearchParams.instock,
  page: parseAsInteger.withDefault(1),
}

const searchTitle = (text: string | null) => text ? `Поиск: ${text}` : 'Поиск'

// Shown while search params are not available, i.e. in the statically rendered page
export function SearchResultsLoading() {
  return pageContentWrapper({
    title: searchTitle(null),
    dark: true,
    overlapped: true,
    children: <PageLoading className="pt-12" />,
  })
}

// Products are searched on the backend in the browser, so reading search params needs a Suspense boundary
export default function SearchResults() {
  const [showFilters, setShowFilters] = useState(false)
  const [filters, setFilters] = useQueryStates(searchParams)
  const query = convertSearchParams(useSearchParams())

  useCatalog()

  const toolbarItem = useMemo(() => {
    return (
      <button type="button" className={handheldItemClass} onClick={() => setShowFilters(true)}>
        <span className={handheldIconClass}><IconAdjustmentsHorizontal size={20} stroke={1.5} /></span>
        <span className={handheldLabelClass}>Фильтры</span>
      </button>
    )
  }, [])

  useToolbar(toolbarItem)

  // the checkbox asks for the products in stock only, the backend's instock=0 would find those out of stock
  const inStock = (filters.instock ?? 0) > 0
  const productFilters = { ...filters, ...searchFilters, instock: inStock ? 1 : null }

  const { data: result, error, refetch } = useQuery({
    // no ordering: the backend puts the best matches of the text first
    queryKey: productKeys.list(filters.page || 1, pageSize, productFilters, ''),
    queryFn: () => loadProducts(filters.page || 1, pageSize, productFilters, ''),
    placeholderData: keepPreviousData // required for filters not to loose choices and attributes
  })

  // A text search brings the manufacturers and prices of the products it finds. Each is counted without its own
  // filter, so picking one keeps the others offered.
  const facets = result?.filters
  const found = result !== undefined && result.count > 0
  const pages = shownPages(result?.pages)
  // the range of a search that finds nothing is a placeholder, it is shown only to change a price picked
  const priceFilter = found || filters.cost !== null ? facets?.cost?.attrs : undefined
  // a single manufacturer is no choice, but the list stays while one is picked, so it can be unpicked
  const brandsFilter = (facets?.manufacturer?.choices?.length ?? 0) > 1 || filters.manufacturer.length > 0
    ? facets?.manufacturer?.choices : undefined

  const handleFilterChanged = (field: string, value: unknown) => {
    setFilters({
      [field]: value,
      page: 1
    })
  }

  let content
  if (result !== undefined) {
    content = (
      <div className="container mb-2 pb-12 md:mb-6">
        <div className="grid gap-x-7.5 lg:grid-cols-3">
          <aside>
            <Offcanvas show={showFilters} onHide={() => setShowFilters(false)}>
              <OffcanvasHeader>
                <h2 className="mb-0 text-h5">Фильтры</h2>
              </OffcanvasHeader>
              <OffcanvasBody>
                {brandsFilter && <div className="mb-6 border-b pb-6">
                  <h3 className={widgetTitleClass}>Производитель</h3>
                  <MultipleChoiceFilter
                    filter={{ name: 'manufacturer', id: 'sw-manufacturer', choices: brandsFilter }}
                    filterValue={filters.manufacturer}
                    onFilterChanged={handleFilterChanged} />
                </div>}
                {priceFilter && <div className="mb-6 border-b pb-6">
                  <h3 className={widgetTitleClass}>Цена</h3>
                  <PriceFilter
                    filter={{ name: 'cost', unit: 'руб', attrs: priceFilter }}
                    filterValue={filters.cost}
                    onFilterChanged={handleFilterChanged} />
                </div>}
                <div>
                  <div className={checkClass()}>
                    <input
                      className={checkInputClass()}
                      type="checkbox"
                      id="sw-instock-check"
                      checked={inStock}
                      onChange={(e) => handleFilterChanged('instock', e.currentTarget.checked ? 1 : null)} />
                    <label className={checkLabelClass} htmlFor="sw-instock-check">Доступно к покупке</label>
                  </div>
                </div>
              </OffcanvasBody>
            </Offcanvas>
          </aside>

          <section className="min-w-0 lg:col-span-2">
            <div className="flex items-center justify-center gap-4 pt-2 pb-6 sm:justify-between sm:pb-12">
              <div className="flex min-h-10 pb-4">
                {result.count > 0 && (
                  <span className="whitespace-nowrap text-white opacity-75">
                    {rupluralize(result.count, ['Найден', 'Найдены', 'Найдены'])}
                    {' '}{result.count}{' '}
                    {rupluralize(result.count, ['товар', 'товара', 'товаров'])}
                  </span>
                )}
              </div>
              {result.totalPages > 1 && (
                <SmallPageSelector
                  pathname={pathname}
                  query={query}
                  totalPages={result.totalPages}
                  currentPage={filters.page} />
              )}
            </div>

            {pages && <SearchPages pages={pages} />}

            <div className="grid gap-x-4 sm:grid-cols-2 md:grid-cols-3" itemScope itemType="http://schema.org/OfferCatalog">
              <meta itemProp="name" content="Результаты поиска" />
              {result.count > 0 ? (
                result.results.map((product, index) => (
                  <div className="mb-6" key={product.id}>
                    <ProductCard product={product} sizes={productImageSizes.search} gtmList="Результаты поиска" gtmPosition={index} />
                    <hr className="sm:hidden" />
                  </div>
                ))
              ) : pages ? (
                <div className="col-span-full text-muted">Товаров по этому запросу не нашлось.</div>
              ) : (
                <div className="col-span-full my-6 text-xl font-light">
                  По вашему запросу ничего не найдено.
                  Попробуйте сократить запрос или задать его по-другому.
                  Убедитесь, что название бренда и модели написано правильно.
                </div>
              )}
            </div>

            {result.totalPages > 1 && (
              <>
                <hr className="my-4" />
                <PageSelector
                  pathname={pathname}
                  query={query}
                  totalPages={result.totalPages}
                  currentPage={filters.page} />
              </>
            )}
          </section>
        </div>
      </div>
    )
  } else if (error) {
    content = (
      <div className="container mb-2 pt-8 pb-12 md:mb-6">
        <LoadError error={error} retry={() => refetch()} />
      </div>
    )
  } else {
    content = <PageLoading className="pt-12" />
  }

  // what the backend made of the text: typing errors corrected, or the closest products when none is just what it says
  const notice = result?.correction ? `Показаны результаты по запросу «${result.correction}»`
    : result?.partial ? 'Точно таких товаров не нашлось, показаны похожие' : undefined

  return pageContentWrapper({
    title: searchTitle(filters.text),
    titleAddon: notice && <p className="mt-2 mb-0 text-white opacity-75" role="status">{notice}</p>,
    dark: true,
    // the results are pulled up over the page header, the error is below it
    overlapped: result !== undefined || !error,
    children: content,
  })
}
