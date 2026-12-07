import Image, { ImageProps } from 'next/image'

import { productImage } from '@/lib/product-image'
import { ProductImage } from '@/lib/types'

type SizedImageProps = Omit<ImageProps, 'src' | 'fill' | 'width' | 'height' | 'style'> & {
  image: string | ProductImage
}

// A product's image, filling the positioned box it is in. An image of known size grows no larger than its pixels:
// Next's optimizer never enlarges an image, and a stretched small one looks blurred, so it stays at its own size in
// the middle of the box.
export default function SizedImage({ image, alt, ...props }: SizedImageProps) {
  const { src, width, height } = productImage(image)
  const img = <Image src={src} fill style={{ objectFit: 'contain' }} alt={alt} {...props} />
  if (!width || !height)
    return img

  return (
    <div className="absolute inset-0 flex items-center justify-center">
      <div className="relative size-full" style={{ maxWidth: width, maxHeight: height }}>
        {img}
      </div>
    </div>
  )
}
