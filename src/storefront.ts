// What this storefront has, for the code that every storefront shares. Of that code, it is the only file
// that differs between storefronts, so the rest is copied as it is.
export const storefront = {
  favorites: false, // products can be marked as favorites, by anyone, and listed at /favorites/
  priceWatches: false, // signed-in users watch prices («Хочу дешевле») and list the watches at /user/watches/
  // the home page's reviews: those that the shop's own account (user 1) wrote on familysew.ru (site 10)
  promoReviews: { user: 1, site: 10 },
  // the backend filters of the products this storefront lists, `baseFilters` in lib/catalog
  productFilters: {
    enabled: true,
  },
}
