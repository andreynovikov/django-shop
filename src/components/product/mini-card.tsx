import Link from 'next/link'

import SizedImage from '@/components/product/sized-image'
import NoImage from '@/components/product/no-image'
import ProductPrice from '@/components/product/price'

import { productImageAlt } from '@/lib/product-image'
import { ProductInfo } from '@/lib/types'

// The width of the image in the related products' carousel (related.tsx): Swiper's 1, 640:2, 770:3 and 1100:4 slides
// across the container (15px gutters, 1260px wide from xl), each less its px-4
const sizes = '(min-width: 1280px) 276px, (min-width: 1100px) calc(25vw - 40px), (min-width: 770px) calc(33.33vw - 42px), (min-width: 640px) calc(50vw - 47px), calc(100vw - 62px)'

export default function ProductMiniCard({ product }: { product: ProductInfo }) {
  return (
    <div className="relative flex min-w-0 flex-col rounded-lg bg-white pb-5 min-[500px]:pb-0">
      <Link
        className="relative inline-block aspect-4/3 w-full overflow-hidden"
        href={`/products/${product.code}`}>
        {product.image ? (
          <SizedImage
            image={product.image}
            sizes={sizes}
            loading="lazy"
            alt={productImageAlt(product)} />
        ) : (
          <NoImage />
        )}
      </Link>
      <div className="flex-auto px-5 py-2">
        <Link className="block pb-1 text-xs text-muted transition-colors hover:text-gray-700" href={`/products/${product.code}`}>
          {product.whatis} {product.partnumber}
        </Link>
        <h3 className="mb-3 text-sm leading-[1.2] font-medium">
          <Link className="text-heading transition-colors hover:text-primary" href={`/products/${product.code}`}>
            {product.title}
          </Link>
        </h3>
        <div className="flex justify-between">
          <div className="text-accent"><ProductPrice product={product} /></div>
        </div>
      </div>
    </div>
  )
}
