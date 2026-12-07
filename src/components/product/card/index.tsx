import Link from 'next/link'
import { IconEye } from '@tabler/icons-react'

import SizedImage from '@/components/product/sized-image'
import NoImage from '@/components/product/no-image'
import ProductPrice from '@/components/product/price'
import { buttonClass } from '@/components/ui/button'
import { contentClass } from '@/components/ui/content'

import { productImageAlt } from '@/lib/product-image'
import { Category, ProductImage, ProductInfo } from '@/lib/types'

import FavoriteIcon from './favorite-icon'
import BasketButton from './basket-button'
import { ProductCardImpression, ProductCardLink } from './ecommerce'

// A Diginetica search hit, shown in the card until the backend's data of the product arrives (search-card.tsx)
export interface SearchProduct {
  id: number
  code: string | undefined
  instock: boolean
  title: string
  price: number
  cost: number
  image: ProductImage | undefined
  isnew: undefined
  recomended: undefined
  enabled: true
  variations: false
  partnumber: undefined
  whatisit: undefined
  whatis: undefined
  shortdescr: undefined
  sales: undefined
  sales_notes: undefined
}

// The width of the card's image in the product grids, for its sizes: a grid column less the card's m-4 p-4 (64px).
// The container has 15px gutters and is 1260px wide from xl, the product grids have a 16px gap, and a sidebar takes a
// third of the container with a 30px gap. Change an entry with the grid it describes.
const productImageSizesBelowLg = '(min-width: 768px) calc(33.33vw - 85px), (min-width: 640px) calc(50vw - 87px), calc(100vw - 94px)'
export const productImageSizes = {
  // 1, sm:2, md:3 and lg:4 columns in the container: the home page, actions, a catalog without sidebar
  wide: `(min-width: 1280px) 232px, (min-width: 1024px) calc(25vw - 84px), ${productImageSizesBelowLg}`,
  // 1, sm:2, md:3 and lg:2 columns beside a sidebar: a catalog with sidebar
  sidebar: `(min-width: 1280px) 333px, (min-width: 1024px) calc(33.33vw - 87px), ${productImageSizesBelowLg}`,
  // 1, sm:2 and md:3 columns, beside a sidebar from lg: the search results
  search: `(min-width: 1280px) 196px, (min-width: 1024px) calc(22.22vw - 85px), ${productImageSizesBelowLg}`,
}

interface ProductCardProps {
  product: ProductInfo | SearchProduct
  sizes?: string  // of the image, one of productImageSizes
  limitedBadges?: boolean
  gtmCategory?: Pick<Category, 'name'>
  gtmList?: string
  gtmPosition?: number
}
export default function ProductCard({ product, sizes = productImageSizes.wide, limitedBadges = false, gtmCategory = undefined, gtmList = '', gtmPosition = 0 }: ProductCardProps) {
  return (
    // Cartzilla's product card: from lg up hovering raises it with a shadow and shows its hidden body below
    <div className="group relative flex h-full min-w-0 flex-col rounded-lg bg-white pb-5 transition-all duration-150 min-[500px]:pb-0 lg:hover:z-10 lg:hover:shadow-lg" itemProp="itemListElement" itemScope itemType="http://schema.org/Offer">
      <ProductCardImpression product={product} gtmList={gtmList} gtmPosition={gtmPosition} />
      <FavoriteIcon product={product} />
      <ProductCardLink className="mt-4 block" product={product} gtmCategory={gtmCategory} gtmList={gtmList} gtmPosition={gtmPosition}>
        <div className="m-4 p-4">
          <div className="relative aspect-square overflow-hidden">
            {product.image ? (
              <SizedImage
                image={product.image}
                sizes={sizes}
                loading="lazy"
                alt={productImageAlt(product)}
                itemProp="image" />
            ) : (
              <NoImage />
            )}
          </div>
        </div>
      </ProductCardLink>
      <div className="relative z-2 flex flex-auto flex-col rounded-lg bg-white px-5 py-2">
        <ProductCardLink className="block pb-1 text-xs text-muted transition-colors hover:text-gray-700" product={product} gtmCategory={gtmCategory} gtmList={gtmList} gtmPosition={gtmPosition}>
          {product.whatisit ?? product.whatis} {product.partnumber}
        </ProductCardLink>
        <h3 className="mb-3 text-base leading-[1.2] font-medium">
          <ProductCardLink className="text-heading transition-colors hover:text-primary" product={product} gtmCategory={gtmCategory} gtmList={gtmList} gtmPosition={gtmPosition} itemProp="url">
            <span itemProp="name">{product.title}</span>
          </ProductCardLink>
        </h3>
        <div className="mt-auto">
          {product.enabled && (
            <div>
              {(product.isnew && !limitedBadges) && <span className="me-2 text-[.8em] font-bold text-info">Новинка</span>}
              {(product.recomended && !limitedBadges) && <span className="me-2 text-[.8em] font-bold text-success">Рекомендуем</span>}
              {product.sales && product.sales.map((notice, index) => (
                notice && <span className="me-2 text-[.8em] font-bold text-danger" key={index}>{notice}</span>
              ))}
            </div>
          )}
          <div className="flex items-center justify-between">
            <div className="text-accent">
              {product.variations && "от "}
              <ProductPrice product={product} microdata />
            </div>
            <div>
              {product.variations ? (
                <Link className={buttonClass({ variant: 'secondary', size: 'sm', block: true })} href={product.variations} aria-label="Выбрать вариант">
                  <IconEye size={14} stroke={1.5} />
                </Link>
              ) : product.enabled && product.instock ? (
                <>
                  <link itemProp="availability" href="http://schema.org/InStock" />
                  <BasketButton product={product} />
                </>
              ) : (
                <>
                  <link itemProp="availability" href="http://schema.org/OutOfStock" />
                  <ProductCardLink className={buttonClass({ variant: 'secondary', size: 'sm', block: true })} product={product} gtmCategory={gtmCategory} gtmList={gtmList} gtmPosition={gtmPosition} aria-label="Подробнее">
                    <IconEye size={14} stroke={1.5} />
                  </ProductCardLink>
                </>
              )}
            </div>
            { /* TODO
                        <ReviewRating value={3} />
                        */
            }
          </div>
        </div>
      </div>
      <div className="invisible absolute top-full left-0 z-1 -mt-5 w-full rounded-b-lg bg-white p-5 opacity-0 transition-all duration-150 lg:group-hover:visible lg:group-hover:opacity-100 lg:group-hover:shadow-lg">
        {product.shortdescr && <div className={`${contentClass({ size: 'ms' })} pb-2`} dangerouslySetInnerHTML={{ __html: product.shortdescr }} itemProp="description"></div>}
        {product.sales_notes && <div className="pb-2 text-ms text-info">{product.sales_notes}</div>}
        {/*
                <div className="mb-2 flex">
                    { product.variations ? (
                        <Link className={buttonClass({ variant: 'success', size: 'sm', block: true })} href={product.variations}>
                            Выбрать
                        </Link>
                    ) : product.enabled && product.instock ? (
                        <button className={buttonClass({ variant: 'success', size: 'sm', block: true })} type="button" onClick={handleCartClick}>
                            <IconShoppingCart size={14} stroke={1.5} className="me-1" />
                            Купить
                        </button>
                    ) : (
                        <Link className={buttonClass({ variant: 'secondary', size: 'sm', block: true })} href={`/products/${product.code}`}>
                            Подробное описание
                        </Link>
                    )}
                </div>
                */
        }
      </div>
    </div>
  )
}
