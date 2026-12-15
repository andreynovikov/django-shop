'use client'

import { useQuery } from '@tanstack/react-query'

import ProductCard from '@/components/product/card'

import { productKeys, loadProducts } from '@/lib/queries'
import { ProductSearchParamsType } from '@/lib/search-params'
import { ProductList } from '@/lib/types'

export interface CategoryProductsQuery {
  filters: ProductSearchParamsType
  order: string
  pageSize: number
}

interface CategoryProductsProps {
  categoryName: string
  query: CategoryProductsQuery
  initialProducts: ProductList
  loadedAt: number  // when the server loaded initialProducts
}

// The page's revalidate: a page that old is rendered again at the next visit, and a younger one was rendered again
// by the backend's revalidation whenever the stock it shows changed
const PAGE_MAX_AGE = 60 * 60 * 1000

// Product list of the category as the server rendered it. The whole list, up to a thousand products, is loaded again
// in the browser only from a page older than that, which the server sends once more while it renders it again.
export default function CategoryProducts({ categoryName, query: { filters, order, pageSize }, initialProducts, loadedAt }: CategoryProductsProps) {
  const { data: products } = useQuery({
    queryKey: productKeys.list(1, pageSize, filters, order),
    queryFn: () => loadProducts(1, pageSize, filters, order),
    initialData: initialProducts,
    initialDataUpdatedAt: loadedAt,
    staleTime: PAGE_MAX_AGE,
  })

  return (
    <div className="product-list py-2">
      {products.results.map((product, index) => (
        <ProductCard
          product={product}
          key={product.id}
          gtmCategory={{ name: categoryName }}
          gtmList="Каталог"
          gtmPosition={index} />
      ))}
    </div>
  )
}
