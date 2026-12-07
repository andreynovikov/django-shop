'use client'

import { Dispatch, SetStateAction, useEffect } from 'react'

import { IconX } from '@tabler/icons-react'

import SizedImage from './sized-image'

import { ProductImage } from '@/lib/types'

export interface Picture {
  image: ProductImage
  alt: string
}

interface ImageGalleryProps {
  currentImage: number,
  pictures: Picture[],
  open: boolean,
  setOpen: Dispatch<SetStateAction<boolean>>
}

export default function ImageGallery({ currentImage, pictures, open, setOpen }: ImageGalleryProps) {
  useEffect(() => {
    if (!open)
      return
    if (currentImage >= 0) {
      const el = document.getElementById(`gallery-image-${currentImage}`)
      if (el !== null)
        el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }
  }, [currentImage, pictures, open])

  if (!open)
    return null

  return (
    <div className="sw-no-body-scroll fixed top-0 left-0 z-9998 h-screen w-screen bg-gray-100">
      <button
        className="absolute top-0 right-0 z-9999 p-4 text-dark"
        type="button"
        onClick={() => setOpen(false)}
        aria-label="Закрыть">
        <IconX size={16} stroke={2} />
      </button>
      <div className="size-full overflow-auto p-2 lg:p-6">
        <div className="grid gap-2 lg:grid-cols-2 lg:gap-4">
          {pictures.map(({ image, alt }, index) => (
            <div key={image.src} id={`gallery-image-${index}`}>
              <div className="relative mx-0 aspect-4/3 w-full bg-white lg:mx-1">
                <SizedImage
                  image={image}
                  alt={alt}
                  // a column of the window less its p-2 (lg:p-6) and the gap
                  sizes="(min-width: 1024px) calc(50vw - 32px), calc(100vw - 16px)"
                />
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
