import { useMemo } from 'react'

import ProductCard from '@/components/product/card'
import { ProductResult } from '@/lib/diginetica'
import { ProductInfo } from '@/lib/types'

// The product code in Diginetica's link, which ends with either '/' or '.html'
const codeRegex = /products\/(.+)(\/|\.html)/

// The search hit as far as the product card needs it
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
  } as unknown as ProductInfo
}

// The hit is shown until the backend's data of the product, which the results load for the whole page, arrives
export default function ProductSearchCard({ result, product, position, sizes }: { result: ProductResult, product?: ProductInfo, position: number, sizes?: string }) {
  const searchProduct = useMemo(() => resultToProduct(result), [result])

  return <ProductCard product={product ?? searchProduct} sizes={sizes} gtmList="Результаты поиска" gtmPosition={position} />
}
