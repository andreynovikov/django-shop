// What this storefront has, for the code that every storefront shares. Of that code, it is the only file
// that differs between storefronts, so the rest is copied as it is.
export const storefront = {
  favorites: false, // products can be marked as favorites, by anyone, and listed at /favorites/
  // the backend filters of the products this storefront lists, `baseFilters` in lib/catalog
  productFilters: {
    enabled: true,
  },
}
