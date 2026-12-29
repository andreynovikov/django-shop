'use client'

import { createContext, ReactNode, Suspense, useContext, useMemo, useState, useSyncExternalStore } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useQueryStates } from 'nuqs'
import { ParsedUrlQuery } from 'querystring'

import ProductCard from '@/components/product/card'
import ProductFilter from '@/components/product/filter'
import PageSelector from '@/components/page-selector'
import { Loading } from '@/components/loading'
import { IconAdjustmentsHorizontal } from '@tabler/icons-react'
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
  page: number
  pageSize: number
}

interface CategoryProductsContextValue {
  query: CategoryProductsQuery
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
  const { query: { categoryId, filters, order, page, pageSize }, initialProducts } = useCategoryProductsContext()
  const [values, setValues] = useQueryStates(productSearchParams)

  // the page comes from the path
  const queryFilters = { ...values, page: undefined }
  // native array params are empty instead of null when unset
  const isFiltered = Object.values(queryFilters).some((value) =>
    value !== null && value !== undefined && !(Array.isArray(value) && value.length === 0))

  const productFilters = { ...queryFilters, ...filters }
  const products = useQuery({
    queryKey: productKeys.list(page, pageSize, productFilters, order),
    queryFn: () => loadProducts(page, pageSize, productFilters, order),
    initialData: isFiltered ? undefined : initialProducts,
    // keeps filter choices and ranges while the next filtered list is loaded
    placeholderData: (previousData, previousQuery) => {
      // queryKey[2] holds the parameters of productKeys.list
      const previousKey = previousQuery?.queryKey[2] as { filters?: ProductSearchParamsType } | undefined
      return previousKey?.filters?.categories === categoryId ? previousData : undefined
    },
    staleTime: pageStaleTime * 1000
  })

  const setFilter: FilterChangeHandler = (name, value) => {
    setValues({ [name]: value } as Partial<typeof values>)
  }

  // The server has no results for filtered lists. Suspense boundaries hydrate one by one, so a list loaded
  // meanwhile for another boundary would not match the server HTML, it is shown once this one is hydrated.
  const hydrated = useSyncExternalStore(subscribeNothing, () => true, () => false)
  const showResults = hydrated || !isFiltered

  return {
    values: values as FilterValues,
    setFilter,
    isFiltered,
    productList: showResults ? products.data : undefined,
    loading: hydrated && products.isLoading,
    linkQuery: filterQuery(queryFilters),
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
  const { values, setFilter, productList } = useCategoryProducts()

  // choices of the unfiltered list until the first filtered one is loaded
  const facets = productList?.filters ?? initialProducts.filters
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
  pathname: string  // path of the first page, the page number is appended to it
  gridClassName: string  // grid columns of the products
  imageSizes: string  // the sizes of the product images in those columns, one of productImageSizes
  seoArticle?: string  // HTML shown below the products
  children?: ReactNode  // shown before the products, each in a column with mb-6
}

interface ShownProducts {
  list?: ProductList  // the category's own products
  fallback?: ProductInfo[]  // products of its subcategories instead, which have no pages
  emptyNote?: string  // why there is nothing to show
}

// The category's products, or when it has none, those of its subcategories that the server picked. A filter that
// matches nothing gets a note, not unrelated products.
function shownProducts(list: ProductList | undefined, fallback: ProductInfo[] | undefined, isFiltered: boolean): ShownProducts {
  if (list === undefined)
    return {}
  if (list.count > 0)
    return { list }
  if (isFiltered)
    return { emptyNote: 'Нет товаров, подходящих под выбранные фильтры' }
  if (fallback?.length)
    return { fallback }
  return { emptyNote: 'В этой категории пока нет товаров' }
}

function ProductGrid({ list, fallback, emptyNote, loading, linkQuery, categoryName, pathname, gridClassName, imageSizes, seoArticle, children }: ProductGridProps & ShownProducts & {
  loading: boolean
  linkQuery?: ParsedUrlQuery  // filters kept in the page links
}) {
  const products = list ? list.results : fallback
  // positions are counted from the first page of the category
  const offset = list ? (list.currentPage - 1) * list.pageSize : 0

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
              gtmList={list ? "Каталог" : "Рекомендуем в каталоге"}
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

      {list !== undefined && list.totalPages > 1 && (
        <>
          <hr className="my-4" />
          <PageSelector
            pathname={pathname}
            query={linkQuery}
            pageInPath
            totalPages={list.totalPages}
            currentPage={list.currentPage} />
        </>
      )}

      {(seoArticle && (products !== undefined || emptyNote !== undefined)) && (
        <div className={`${cardClass} mt-7.5 mb-6`}>
          <div className={`${contentClass()} px-6 py-5`} dangerouslySetInnerHTML={{ __html: seoArticle }}></div>
        </div>
      )}
    </>
  )
}

function CurrentProductGrid(props: ProductGridProps) {
  const { fallback } = useCategoryProductsContext()
  const { isFiltered, productList, loading, linkQuery } = useCategoryProducts()

  return (
    <ProductGrid
      {...shownProducts(productList, fallback, isFiltered)}
      loading={loading}
      linkQuery={linkQuery}
      {...props} />
  )
}

// Products of the subcategories are shown when the category has none of its own
export function CategoryProducts(props: ProductGridProps) {
  const { initialProducts, fallback } = useCategoryProductsContext()

  return (
    // the server renders unfiltered products, the query is applied after hydration
    <Suspense fallback={<ProductGrid {...shownProducts(initialProducts, fallback, false)} loading={false} {...props} />}>
      <CurrentProductGrid {...props} />
    </Suspense>
  )
}
