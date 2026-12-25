// What this storefront has, for the components that every storefront shares. Of those, it is the only file
// that differs between storefronts, so the others are copied as they are.
export const storefront = {
  favorites: false, // products can be marked as favorites, by anyone, and listed at /favorites/
  priceWatches: false, // signed-in users watch prices («Хочу дешевле») and list the watches at /user/watches/
  productPages: false, // products have their own pages, so carts and orders link to them
  reservations: false, // store assistants list and close their stores' reservations at /user/reservations/
  // the backend filters of the products this storefront lists, `baseFilters` in lib/catalog
  productFilters: {
    enabled: true,
  },
}
