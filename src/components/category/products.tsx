'use client'

import { createContext, MouseEvent, ReactNode, Suspense, useContext, useEffect, useEffectEvent, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { ParsedUrlQuery } from 'querystring'
import { useInfiniteQuery } from '@tanstack/react-query'
import { useQueryStates } from 'nuqs'

import ProductCard from '@/components/product/card'
import ProductFilter from '@/components/product/filter'
import PageSelector, { getPageHref } from '@/components/page-selector'
import { ButtonLoading, Loading } from '@/components/loading'
import { IconAdjustmentsHorizontal } from '@tabler/icons-react'
import { buttonClass } from '@/components/ui/button'
import { cardClass } from '@/components/ui/card'
import { contentClass } from '@/components/ui/content'
import { handheldIconClass, handheldItemClass, handheldLabelClass } from '@/components/ui/handheld-toolbar'
import Offcanvas, { OffcanvasHeader, OffcanvasBody } from '@/components/ui/offcanvas'
import { widgetTitleClass } from '@/components/ui/widget'

import { productKeys, loadProducts } from '@/lib/queries'
import { useToolbar } from '@/lib/toolbar'
import { productSearchParams, productSearchParamsSerializer, ProductSearchParamsType } from '@/lib/search-params'
import { CategoryFilter, ProductFilterFacet, ProductInfo, ProductList } from '@/lib/types'

const pageStaleTime = 3600

// nothing changes after hydration, so there is nothing to subscribe to
const subscribeNothing = () => () => {}

type FilterValues = Partial<Record<string, unknown>>
type FilterChangeHandler = (name: string, value: unknown) => void

// Product list of the category as the server rendered it, filters from the query are applied on the client
export interface CategoryProductsQuery {
  categoryId: number
  filters: ProductSearchParamsType  // category filters, they take precedence over the query ones
  order: string
  page: number  // the first page shown, from the path; the following ones are loaded as the user scrolls
  pageSize: number
}

interface CategoryProductsContextValue {
  query: CategoryProductsQuery
  pathname: string  // path of the first page, the page number is appended to it
  initialProducts: ProductList
  fallback?: ProductInfo[]  // shown instead of the products when the category has none of its own
}

const CategoryProductsContext = createContext<CategoryProductsContextValue | null>(null)

// Holds the server loaded products once for both the filters and the product grid
export function CategoryProductsProvider({ children, ...value }: CategoryProductsContextValue & { children: ReactNode }) {
  return (
    <CategoryProductsContext.Provider value={value}>
      {children}
    </CategoryProductsContext.Provider>
  )
}

function useCategoryProductsContext() {
  const context = useContext(CategoryProductsContext)
  if (context === null)
    throw new Error('CategoryProductsProvider is missing')
  return context
}

// Query of the page links of a filtered list
function filterQuery(filters: ProductSearchParamsType) {
  const params = new URLSearchParams(productSearchParamsSerializer(filters))
  const query: ParsedUrlQuery = {}
  for (const key of params.keys())
    query[key] = params.getAll(key)
  return query
}

// Reads search params, so callers need a Suspense boundary to keep the rest of the page statically rendered
function useCategoryProducts() {
  const { query: { categoryId, filters, order, page, pageSize }, pathname, initialProducts } = useCategoryProductsContext()
  const [values, setValues] = useQueryStates(productSearchParams)
  const router = useRouter()

  // the page comes from the path
  const queryFilters = { ...values, page: undefined }
  // native array params are empty instead of null when unset
  const isFiltered = Object.values(queryFilters).some((value) =>
    value !== null && value !== undefined && !(Array.isArray(value) && value.length === 0))

  const productFilters = { ...queryFilters, ...filters }
  const products = useInfiniteQuery({
    queryKey: productKeys.listPages(page, pageSize, productFilters, order),
    queryFn: ({ pageParam }) => loadProducts(pageParam, pageSize, productFilters, order),
    initialPageParam: page,
    getNextPageParam: (lastPage) => lastPage.currentPage < lastPage.totalPages ? lastPage.currentPage + 1 : undefined,
    initialData: isFiltered ? undefined : { pages: [initialProducts], pageParams: [page] },
    // keeps filter choices and ranges while the next filtered list is loaded
    placeholderData: (previousData, previousQuery) => {
      const previousKey = previousQuery?.queryKey[3] as { filters?: ProductSearchParamsType } | undefined
      return previousKey?.filters?.categories === categoryId ? previousData : undefined
    },
    staleTime: pageStaleTime * 1000,
    // the back button returns to the pages loaded on scroll
    gcTime: pageStaleTime * 1000,
  })

  const setFilter: FilterChangeHandler = (name, value) => {
    const change = { [name]: value } as Partial<typeof values>
    if (page > 1)
      // the filtered list starts from its first page
      router.push(productSearchParamsSerializer(pathname + window.location.search, change), { scroll: false })
    else
      setValues(change)
  }

  // The server has no results for filtered lists. Suspense boundaries hydrate one by one, so a list loaded
  // meanwhile for another boundary would not match the server HTML, it is shown once this one is hydrated.
  const hydrated = useSyncExternalStore(subscribeNothing, () => true, () => false)
  const showResults = hydrated || !isFiltered

  const nextPage: NextPageLoader = {
    loading: products.isFetching,
    // after an error the page is loaded by a click only
    auto: !products.isFetchNextPageError && !products.isPlaceholderData,
    onLoad: () => products.fetchNextPage({ cancelRefetch: false }),
  }

  return {
    values: values as FilterValues,
    setFilter,
    isFiltered,
    productPages: showResults ? products.data?.pages : undefined,
    loading: hydrated && products.isLoading,
    linkQuery: filterQuery(queryFilters),
    nextPage,
  }
}

function FilterList({ filters, facets, values, onFilterChanged }: {
  filters: CategoryFilter[]
  facets?: Record<string, ProductFilterFacet>
  values: FilterValues
  onFilterChanged: FilterChangeHandler
}) {
  return filters.map((filter, index) => (
    <div className={index === filters.length - 1 ? "" : "mb-6 border-b pb-6"} key={filter.id}>
      <h3 className={widgetTitleClass}>{filter.label}</h3>
      <ProductFilter
        filter={{ ...filter, ...facets?.[filter.name] }}
        filterValue={values[filter.name] ?? null}
        onFilterChanged={onFilterChanged} />
    </div>
  ))
}

function CurrentFilterList({ filters }: { filters: CategoryFilter[] }) {
  const { initialProducts } = useCategoryProductsContext()
  const { values, setFilter, productPages } = useCategoryProducts()

  // choices of the unfiltered list until the first filtered one is loaded
  const facets = productPages?.[0].filters ?? initialProducts.filters
  return <FilterList filters={filters} facets={facets} values={values} onFilterChanged={setFilter} />
}

const ignoreFilterChange = () => {}

// Filters in the sidebar from lg up, in an offcanvas opened from the handheld toolbar below lg
export function CategoryFilters({ filters }: { filters: CategoryFilter[] }) {
  const { initialProducts } = useCategoryProductsContext()
  const [showFilters, setShowFilters] = useState(false)

  const toolbarItem = useMemo(() => (
    <button type="button" className={handheldItemClass} onClick={() => setShowFilters(true)}>
      <span className={handheldIconClass}><IconAdjustmentsHorizontal size={20} stroke={1.5} /></span>
      <span className={handheldLabelClass}>Фильтры</span>
    </button>
  ), [])

  useToolbar(toolbarItem)

  return (
    <Offcanvas show={showFilters} onHide={() => setShowFilters(false)}>
      <OffcanvasHeader>
        <h2 className="mb-0 text-h5">Фильтры</h2>
      </OffcanvasHeader>
      <OffcanvasBody>
        {/* the server renders unset filters, the query is applied after hydration */}
        <Suspense fallback={<FilterList filters={filters} facets={initialProducts.filters} values={{}} onFilterChanged={ignoreFilterChange} />}>
          <CurrentFilterList filters={filters} />
        </Suspense>
      </OffcanvasBody>
    </Offcanvas>
  )
}

interface ProductGridProps {
  categoryName: string
  gridClassName: string  // grid columns of the products
  imageSizes: string  // the sizes of the product images in those columns, one of productImageSizes
  seoArticle?: string  // HTML shown below the products, see SeoArticle
  children?: ReactNode  // shown before the products, each in a column with mb-6
}

interface NextPageLoader {
  loading: boolean
  auto: boolean  // loads the page when its link comes near
  onLoad: () => void
}

// Whether the user has scrolled the page. It may be scrolled already, e.g. when the back button returns to it.
function useScrolled() {
  const [scrolled, setScrolled] = useState(false)

  useEffect(() => {
    if (scrolled)
      return
    const handleScroll = () => setScrolled(true)
    window.addEventListener('scroll', handleScroll, { passive: true, once: true })
    return () => window.removeEventListener('scroll', handleScroll)
  }, [scrolled])

  const isOffTop = useSyncExternalStore(subscribeNothing, () => window.scrollY > 0, () => false)
  return scrolled || isOffTop
}

// Robots render the page in a tall window without scrolling. The next page is loaded only after the user has
// scrolled, so robots get the products of this page only and follow the link to the next one.
function NextPageLink({ href, loading = false, auto = false, onLoad }: Partial<NextPageLoader> & { href: string }) {
  const ref = useRef<HTMLAnchorElement>(null)
  const scrolled = useScrolled()
  const load = useEffectEvent(() => onLoad?.())

  useEffect(() => {
    const link = ref.current
    if (!auto || loading || link === null || !scrolled)
      return
    // a new observer reports the link at once, so the next page follows a short one without scrolling
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting)
        load()
    }, { rootMargin: '0px 0px 100% 0px' })
    observer.observe(link)
    return () => observer.disconnect()
  }, [auto, loading, scrolled])

  const handleClick = (event: MouseEvent<HTMLAnchorElement>) => {
    // the server rendered link, or one opened in a new tab or window, goes to the page
    if (onLoad === undefined || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey)
      return
    event.preventDefault()
    if (!loading)
      onLoad()
  }

  return (
    <div className="mb-6 text-center">
      <Link ref={ref} className={buttonClass({ variant: 'outline-secondary' })} href={href} prefetch={false} onClick={handleClick} aria-busy={loading}>
        Показать ещё
        {loading && <ButtonLoading />}
      </Link>
    </div>
  )
}

// Robots look for the article at the category's address and don't scroll, so they get it below the first page. Once the
// user scrolls, the following pages are loaded in its place, and it returns below the last of them.
function SeoArticle({ html, complete }: { html: string, complete: boolean }) {
  const scrolled = useScrolled()
  if (scrolled && !complete)
    return null

  return (
    <div className={`${cardClass} mt-7.5 mb-6`}>
      <div className={`${contentClass()} px-6 py-5`} dangerouslySetInnerHTML={{ __html: html }}></div>
    </div>
  )
}

// A product moved to the next page between loads would be shown twice
function pageProducts(pages: ProductList[]) {
  const ids = new Set<number>()
  return pages.flatMap((page) => page.results).filter((product) => {
    if (ids.has(product.id))
      return false
    ids.add(product.id)
    return true
  })
}

interface ShownProducts {
  pages?: ProductList[]  // the category's own products, loaded one page after another
  fallback?: ProductInfo[]  // products of its subcategories instead, which have no pages
  emptyNote?: string  // why there is nothing to show
}

// The category's products, or when it has none, those of its subcategories that the server picked. A filter that
// matches nothing gets a note, not unrelated products.
function shownProducts(pages: ProductList[] | undefined, fallback: ProductInfo[] | undefined, isFiltered: boolean): ShownProducts {
  if (pages === undefined)
    return {}
  if (pages[0].count > 0)
    return { pages }
  if (isFiltered)
    return { emptyNote: 'Нет товаров, подходящих под выбранные фильтры' }
  if (fallback?.length)
    return { fallback }
  return { emptyNote: 'В этой категории пока нет товаров' }
}

// Pages loaded one after another are shown as one list, followed by the link to the next page and the page links
function ProductGrid({ pages, fallback, emptyNote, loading, linkQuery, nextPage, categoryName, gridClassName, imageSizes, seoArticle, children }: ProductGridProps & ShownProducts & {
  loading: boolean
  linkQuery?: ParsedUrlQuery  // filters kept in the page links
  nextPage?: NextPageLoader
}) {
  const { pathname } = useCategoryProductsContext()
  const first = pages?.[0]
  const last = pages?.[pages.length - 1]
  // positions are counted from the first page of the category
  const offset = first ? (first.currentPage - 1) * first.pageSize : 0
  const products = pages ? pageProducts(pages) : fallback
  const loaded = products !== undefined || emptyNote !== undefined

  return (
    <>
      <div className={`grid gap-x-4 ${gridClassName}`}>
        {children}
        {loading && (
          <Loading className="mb-6 flex items-center justify-center" mega />
        )}
        {products?.map((product, index) => (
          <div className="mb-6" key={product.id}>
            <ProductCard
              product={product}
              sizes={imageSizes}
              gtmCategory={{ name: categoryName }}
              gtmList={pages ? "Каталог" : "Рекомендуем в каталоге"}
              gtmPosition={offset + index} />
            <hr className="sm:hidden" />
          </div>
        ))}
      </div>

      {(emptyNote && !loading) && (
        <div className={`${cardClass} mb-6`}>
          <p className="px-6 py-5">{emptyNote}</p>
        </div>
      )}

      {(first !== undefined && last !== undefined && last.totalPages > 1) && (
        <>
          {last.currentPage < last.totalPages && (
            <NextPageLink href={getPageHref(last.currentPage + 1, pathname, linkQuery, true)} {...nextPage} />
          )}
          <hr className="my-4" />
          <PageSelector
            pathname={pathname}
            query={linkQuery}
            pageInPath
            totalPages={last.totalPages}
            currentPage={first.currentPage}
            lastCurrentPage={last.currentPage} />
        </>
      )}

      {(seoArticle && loaded) && (
        <SeoArticle html={seoArticle} complete={last === undefined || last.currentPage >= last.totalPages} />
      )}
    </>
  )
}

function CurrentProductGrid(props: ProductGridProps) {
  const { fallback } = useCategoryProductsContext()
  const { isFiltered, productPages, loading, linkQuery, nextPage } = useCategoryProducts()

  return (
    <ProductGrid
      {...shownProducts(productPages, fallback, isFiltered)}
      loading={loading}
      linkQuery={linkQuery}
      nextPage={nextPage}
      {...props} />
  )
}

// Products of the subcategories are shown when the category has none of its own
export function CategoryProducts(props: ProductGridProps) {
  const { initialProducts, fallback } = useCategoryProductsContext()

  return (
    // the server renders unfiltered products, the query is applied after hydration
    <Suspense fallback={<ProductGrid {...shownProducts([initialProducts], fallback, false)} loading={false} {...props} />}>
      <CurrentProductGrid {...props} />
    </Suspense>
  )
}
