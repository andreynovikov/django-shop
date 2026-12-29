'use client'

import { Suspense, useSyncExternalStore } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useQueryStates } from 'nuqs'
import { ParsedUrlQuery } from 'querystring'

import ProductCard from '@/components/product/card'
import PageSelector from '@/components/page-selector'

import { productKeys, loadProducts } from '@/lib/queries'
import { productSearchParams, productSearchParamsSerializer, ProductSearchParamsType } from '@/lib/search-params'
import { ProductList } from '@/lib/types'

const pageStaleTime = 3600

// nothing changes after hydration, so there is nothing to subscribe to
const subscribeNothing = () => () => {}

// Product list of the category as the server rendered it, filters from the query are applied on the client
export interface CategoryProductsQuery {
  filters: ProductSearchParamsType  // category filters, they take precedence over the query ones
  order: string
  page: number  // from the path
  pageSize: number
}

interface CategoryProductsProps {
  categoryName: string
  pathname: string  // path of the first page, the page number is appended to it
  query: CategoryProductsQuery
  initialProducts: ProductList
  seoArticle?: string  // HTML shown below the products
}

// Query of the page links of a filtered list
function filterQuery(filters: ProductSearchParamsType) {
  const params = new URLSearchParams(productSearchParamsSerializer(filters))
  const query: ParsedUrlQuery = {}
  for (const key of params.keys())
    query[key] = params.getAll(key)
  return query
}

function ProductGrid({ products, offset, categoryName, pathname, linkQuery, seoArticle }: {
  products: ProductList | undefined
  offset: number  // position of the page's first product in the list
  categoryName: string
  pathname: string
  linkQuery?: ParsedUrlQuery  // filters kept in the page links
  seoArticle?: string
}) {
  return (
    <>
      {products?.results.map((product, index) => (
        <ProductCard
          product={product}
          key={product.id}
          gtmCategory={{ name: categoryName }}
          gtmList="Каталог"
          gtmPosition={offset + index} />
      ))}
      {products !== undefined && products.totalPages > 1 && (
        // a row of its own in the page's wrapping flex
        <div className="w-full">
          <PageSelector
            pathname={pathname}
            query={linkQuery}
            pageInPath
            totalPages={products.totalPages}
            currentPage={products.currentPage} />
        </div>
      )}
      {seoArticle && products !== undefined && (
        <div className="backend-content w-full pt-4" dangerouslySetInnerHTML={{ __html: seoArticle }} />
      )}
    </>
  )
}

// Reads search params, so it needs a Suspense boundary to keep the rest of the page statically rendered
function CurrentProductGrid({ categoryName, pathname, query: { filters, order, page, pageSize }, initialProducts, seoArticle }: CategoryProductsProps) {
  const [values] = useQueryStates(productSearchParams)

  // the page comes from the path
  const queryFilters = { ...values, page: undefined }
  // native array params are empty instead of null when unset
  const isFiltered = Object.values(queryFilters).some((value) =>
    value !== null && value !== undefined && !(Array.isArray(value) && value.length === 0))

  const productFilters = { ...queryFilters, ...filters }
  const { data: products } = useQuery({
    queryKey: productKeys.list(page, pageSize, productFilters, order),
    queryFn: () => loadProducts(page, pageSize, productFilters, order),
    initialData: isFiltered ? undefined : initialProducts,
    staleTime: pageStaleTime * 1000
  })

  // The server has no results for filtered lists, they are shown once hydrated so the HTML matches
  const hydrated = useSyncExternalStore(subscribeNothing, () => true, () => false)

  return (
    <ProductGrid
      products={hydrated || !isFiltered ? products : undefined}
      offset={(page - 1) * pageSize}
      categoryName={categoryName}
      pathname={pathname}
      linkQuery={filterQuery(queryFilters)}
      seoArticle={seoArticle} />
  )
}

// A page of the category's products, the query (e.g. ?instock=1) filters them further
export default function CategoryProducts(props: CategoryProductsProps) {
  return (
    // the server renders unfiltered products, the query is applied after hydration
    <Suspense fallback={
      <ProductGrid
        products={props.initialProducts}
        offset={(props.query.page - 1) * props.query.pageSize}
        categoryName={props.categoryName}
        pathname={props.pathname}
        seoArticle={props.seoArticle} />
    }>
      <CurrentProductGrid {...props} />
    </Suspense>
  )
}
