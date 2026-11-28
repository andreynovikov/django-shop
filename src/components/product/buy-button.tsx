'use client'

import Link from 'next/link'

import { ButtonLoading } from '@/components/loading'

import useBasket from '@/lib/basket'
import { Product, ProductInfo } from '@/lib/types'

// Puts the product in the basket, also when it is out of stock. A product with variations links to them instead:
// `variations` is the URL of the catalog page that lists them
export default function BuyButton({ product, className }: { product: ProductInfo | Product, className: string }) {
  const { addItem, addingProductId } = useBasket()
  const isAdding = addingProductId === product.id

  if (product.variations)
    return <Link className={className} href={product.variations}>Выбрать</Link>

  return (
    <button className={className} type="button" onClick={() => addItem(product)} disabled={isAdding}>
      {product.instock > 0 ? "Купить" : "Сообщить о поступлении"}
      {isAdding && <ButtonLoading />}
    </button>
  )
}
