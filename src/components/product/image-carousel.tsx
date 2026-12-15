'use client'

import { useEffect, useRef, useState } from 'react'

import Image from 'next/image'

import { Swiper, SwiperSlide, SwiperClass } from 'swiper/react'
import { FreeMode, Navigation, Pagination, Thumbs } from 'swiper/modules'
import { IconChevronLeft, IconChevronRight } from '@tabler/icons-react'

import { carouselIconSizes, carouselNavClass } from '@/components/ui/carousel'

import ImageGallery from './image-gallery'

import { ProductImage } from '@/lib/types'

interface ImageCarouselProps {
  image: string,
  images: ProductImage[],
  alt: string,
}

export default function ImageCarousel({ image, images, alt }: ImageCarouselProps) {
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
      >
        <span className={carouselNavClass({ side: 'prev', size: 'lg', fromSm: true })}><IconChevronLeft size={carouselIconSizes.lg} stroke={2} /></span>
        {/* Swiper's styles are unlayered, display utilities on slides need ! */}
        <SwiperSlide key={image} className="relative flex! aspect-4/3">
          <Image
            src={image}
            fill
            style={{ objectFit: "contain", cursor: "pointer" }}
            sizes="(max-width: 1024px) 100vw, 800px"
            onClick={() => setGalleryOpen(true)}
            priority
            itemProp="image"
            loading="eager"
            alt={alt}
            role="button" />
        </SwiperSlide>
        {images && images.map((image, index) => (
          <SwiperSlide key={image.src} className="relative flex! aspect-4/3">
            <Image
              src={image.src}
              fill
              style={{ objectFit: "contain", cursor: "pointer" }}
              sizes="(max-width: 1024px) 100vw, 800px"
              onClick={() => setGalleryOpen(true)}
              loading="lazy"
              alt={`${alt} - №${index + 1}`}
              role="button" />
          </SwiperSlide>
        ))}
        <span className={carouselNavClass({ side: 'next', size: 'lg', fromSm: true })}><IconChevronRight size={carouselIconSizes.lg} stroke={2} /></span>
      </Swiper>
      {images && <Swiper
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
        <SwiperSlide className="relative inline-block! rounded-md border" style={{ width: 80, height: 80 }}>
          <Image
            src={image}
            fill
            style={{ objectFit: 'contain' }}
            sizes="80px"
            loading="lazy"
            alt="" />
        </SwiperSlide>
        {images.map(image => (
          <SwiperSlide key={image.src} className="relative inline-block! rounded-md border" style={{ width: 80, height: 80 }}>
            <Image
              src={image.src}
              fill
              style={{ objectFit: 'contain' }}
              sizes="80px"
              loading="lazy"
              alt="" />
          </SwiperSlide>
        ))}
        <span className={carouselNavClass({ side: 'next', size: 'sm' })}><IconChevronRight size={carouselIconSizes.sm} stroke={2} /></span>
      </Swiper>}
      <ImageGallery
        currentImage={currentIndex}
        images={[
          image,
          ...(images ?? []).map(image => image.src)
        ]}
        open={galleryOpen}
        setOpen={setGalleryOpen} />
    </>
  )
}