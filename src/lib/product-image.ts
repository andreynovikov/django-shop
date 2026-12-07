import { ProductImage } from './types'

// A product's image or big image. The backend used to send their URLs, and now sends objects with their sizes; pages
// rendered before the change still hold the URLs.
export function productImage(image: string | ProductImage): ProductImage
export function productImage(image: string | ProductImage | undefined): ProductImage | undefined
export function productImage(image: string | ProductImage | undefined) {
  if (!image)
    return undefined
  return typeof image === 'string' ? { src: image } : image
}

// The alt text of a product's image: what it is and its title, e.g. "Швейная машина Janome 1225s"
export function productImageAlt(product: { title: string, whatisit?: string, whatis?: string }) {
  return [product.whatisit || product.whatis, product.title].filter(Boolean).join(' ')
}
