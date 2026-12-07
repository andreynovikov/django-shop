import { useMemo } from 'react'

import { useQuery } from '@tanstack/react-query'

import ProductCard, { SearchProduct } from '@/components/product/card'
import { ProductResult } from "@/lib/diginetica"

import { productKeys, loadProductInfo } from '@/lib/queries'

// The product code in Diginetica's link, which ends with either '/' or '.html'
const codeRegex = /products\/(.+)(\/|\.html)/

// The search hit in the shape of the product card's data
function resultToProduct(result: ProductResult) {
  const matches = result.link_url.match(codeRegex)
  return {
    id: Number(result.id),
    code: matches !== null ? matches[1] : undefined,
    enabled: true,
    variations: false,
    instock: result.available,
    title: result.name,
    price: Number(result.price),
    cost: Number(result.price),
    image: result.image_url ? { src: result.image_url } : undefined,
  } as SearchProduct
}

export default function ProductSearchCard({ result, position, sizes }: { result: ProductResult, position: number, sizes?: string }) {
  const searchProduct = useMemo(() => resultToProduct(result), [result])

  // Render from the search hit immediately and use current storefront data when Django responds.
  const { data: product, isSuccess } = useQuery({
    queryKey: productKeys.info(Number(result.id)),
    queryFn: () => loadProductInfo(Number(result.id)),
  })

  return <ProductCard product={isSuccess ? product : searchProduct} sizes={sizes} gtmList="Результаты поиска" gtmPosition={position} />
}