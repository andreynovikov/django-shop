'use client'

import { useEffect, useMemo, useRef, useState } from 'react'

import { Swiper, SwiperSlide, SwiperClass } from 'swiper/react'
import { FreeMode, Navigation, Pagination, Thumbs } from 'swiper/modules'
import { IconChevronLeft, IconChevronRight } from '@tabler/icons-react'

import { carouselIconSizes, carouselNavClass } from '@/components/ui/carousel'

import SizedImage from './sized-image'
import ImageGallery, { Picture } from './image-gallery'

import { ProductImage } from '@/lib/types'

// The width of a slide on the product page: 7 of 12 columns from lg, in its card's px-6 and lg:px-4 in the container
// (15px gutters, 1260px wide from xl)
const slideSizes = '(min-width: 1280px) 664px, (min-width: 1024px) calc(58.33vw - 71px), calc(100vw - 78px)'

interface ImageCarouselProps {
  image: ProductImage,
  images: ProductImage[] | undefined,  // the backend leaves out an empty list
  alt: string,
}

export default function ImageCarousel({ image, images, alt }: ImageCarouselProps) {
  // the main image, then the additional ones numbered from 1
  const pictures: Picture[] = useMemo(() => [
    { image, alt },
    ...(images ?? []).map((image, index) => ({ image, alt: `${alt} - №${index + 1}` })),
  ], [image, images, alt])
  const [thumbsSwiper, setThumbsSwiper] = useState<SwiperClass>()
  const [currentIndex, setCurrentIndex] = useState(-1)
  const [galleryOpen, setGalleryOpen] = useState(false)

  // Give the gallery its own history entry so the browser's Back button closes it. Only that entry is touched: any
  // other hash, such as #reviews, stays in the address.
  const pushedGalleryEntry = useRef(false)
  useEffect(() => {
    const inGalleryEntry = window.location.hash.startsWith('#galleryOpen')
    if (galleryOpen) {
      if (!inGalleryEntry) {
        window.history.pushState({}, '', window.location.href.split('#')[0] + '#galleryOpen')
        pushedGalleryEntry.current = true
      }
    } else {
      // Closed on the page, Back has not left the entry yet. One this page didn't push, after a reload or in a link,
      // loses its hash instead, as going back could leave the page.
      if (inGalleryEntry) {
        if (pushedGalleryEntry.current)
          window.history.back()
        else
          window.history.replaceState(window.history.state, '', window.location.href.split('#')[0])
      }
      pushedGalleryEntry.current = false
    }
  }, [galleryOpen])

  useEffect(() => {
    const handleBackEvent = () => {
      setGalleryOpen(false)
    }
    window.addEventListener('popstate', handleBackEvent)
    return () => window.removeEventListener('popstate', handleBackEvent)
  }, [setGalleryOpen])

  return (
    <>
      <Swiper
        modules={[Navigation, Pagination, Thumbs]}
        pagination={{
          clickable: true
        }}
        thumbs={{
          swiper: thumbsSwiper
        }}
        breakpoints={{
          0: {
            navigation: false
          },
          640: {
            pagination: false,
            navigation: {
              prevEl: '.nav-button-prev',
              nextEl: '.nav-button-next',
              addIcons: false
            }
          }
        }}
        observer
        observeParents
        onActiveIndexChange={(swiper) => setCurrentIndex(swiper.realIndex)}
        // The server renders the pagination for every width, from sm up it stays hidden until Swiper disables it
        className="sm:[&>.swiper-pagination]:hidden"
      >
        <span className={carouselNavClass({ side: 'prev', size: 'lg', fromSm: true })}><IconChevronLeft size={carouselIconSizes.lg} stroke={2} /></span>
        {pictures.map(({ image, alt }, index) => (
          // Swiper's styles are unlayered, display utilities on slides need !. The whole slide opens the gallery, a
          // small image doesn't fill it.
          <SwiperSlide key={image.src} className="relative flex! aspect-4/3 cursor-pointer" onClick={() => setGalleryOpen(true)}>
            <SizedImage
              image={image}
              sizes={slideSizes}
              {...(index === 0 ? { priority: true, loading: 'eager', itemProp: 'image' } : { loading: 'lazy' })}
              alt={alt}
              role="button" />
          </SwiperSlide>
        ))}
        <span className={carouselNavClass({ side: 'next', size: 'lg', fromSm: true })}><IconChevronRight size={carouselIconSizes.lg} stroke={2} /></span>
      </Swiper>
      {pictures.length > 1 && <Swiper
        slidesPerView={'auto'}
        spaceBetween={10}
        freeMode={true}
        navigation={{
          prevEl: '.nav-button-prev',
          nextEl: '.nav-button-next',
          addIcons: false
        }}
        modules={[FreeMode, Navigation, Thumbs]}
        watchSlidesProgress
        onSwiper={setThumbsSwiper}
        className="my-2 hidden! md:block!"
      >
        <span className={carouselNavClass({ side: 'prev', size: 'sm' })}><IconChevronLeft size={carouselIconSizes.sm} stroke={2} /></span>
        {pictures.map(({ image }) => (
          <SwiperSlide key={image.src} className="relative inline-block! rounded-md border" style={{ width: 80, height: 80 }}>
            {/* the thumbnails repeat the slides, which name the images */}
            <SizedImage image={image} sizes="80px" loading="lazy" alt="" />
          </SwiperSlide>
        ))}
        <span className={carouselNavClass({ side: 'next', size: 'sm' })}><IconChevronRight size={carouselIconSizes.sm} stroke={2} /></span>
      </Swiper>}
      <ImageGallery
        currentImage={currentIndex}
        pictures={pictures}
        open={galleryOpen}
        setOpen={setGalleryOpen} />
    </>
  )
}