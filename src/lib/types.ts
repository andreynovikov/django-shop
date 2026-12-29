export interface PaginatedResult<T> {
  next: string | null
  previous: string | null
  count: number
  totalPages: number
  currentPage: number
  pageSize: number
  results: T[]
}

export type JSONValue =
  | string
  | number
  | boolean
  | null
  | { [x: string]: JSONValue }
  | Array<JSONValue>

// A product's image, with its size in pixels where the backend knows it
export interface ProductImage {
  src: string
  width?: number
  height?: number
}

interface CategoryBreadcrumb {
  id: number
  slug: string
  name: string
}

export interface CategoryFilter {
  name: string
  id: string
  class: string
  label: string
  widget: string
  unit?: string
}

export interface CategoryTreeItem {
  id: number
  name: string
  subname: string
  active: boolean
  hidden: boolean
  feed: boolean
  slug: string
  svg_icon?: string
  image?: string
  children?: Array<CategoryTreeItem>
}

export type CategoryTree = Array<CategoryTreeItem>

export interface CategoryBrief {
  id: number
  name: string
  slug: string
  path: {
    uri: string
    breadcrumbs: Array<CategoryBreadcrumb>
  }
}

export interface Category {
  id: number
  name: string
  subname?: string
  seotitle?: string
  slug: string
  seodescr?: string
  article?: string
  seoarticle?: string
  svg_icon?: string
  image?: string
  product_order?: string
  path: {
    uri: string
    breadcrumbs: Array<CategoryBreadcrumb>
  }
  filters?: Array<CategoryFilter>
  children?: Array<CategoryTreeItem>
}

// Choices and ranges of a category filter for the current product list
export interface ProductFilterFacet {
  id: string
  choices?: Array<[string | number, string]>
  attrs?: {
    step?: number
    min_value?: number
    max_value?: number
  }
}

export type ProductList = PaginatedResult<ProductInfo> & {
  filters?: Record<string, ProductFilterFacet>
  // of a text search
  correction?: string  // the text as it was understood, when it had typing errors
  partial?: boolean  // no product is just what the text says, these are the closest
  pages?: FoundPages  // on the first page only
}

// What a text search finds besides products, the best matches first
export interface FoundPages {
  categories: Array<{
    id: number
    name: string
    path: string  // slugs, as in CategoryInfo's path.uri
    parents: string[]  // names of the categories it is in, the outermost first
  }>
  stores?: FoundStores
  entries: Array<{ id: number, title: string, url: string }>
}

// Set when the text finds stores or asks for them. Without results a link to all of them is due.
export interface FoundStores {
  count: number  // the results may have fewer
  results: Array<{ id: number, name: string, city: string, address: string, address2: string, hours: string }>
  city?: { id?: number, name: string }  // the only city of the results, or the one asked for that has no store
}

// What the search box offers for the text typed so far
export interface ProductSuggestions {
  correction?: string  // as in ProductList
  partial?: boolean
  matched?: string[]  // words of the titles that are other forms or synonyms of those typed
  queries: string[]  // popular ones that have the words typed
  products: Array<Pick<ProductInfo, 'id' | 'code' | 'title' | 'cost' | 'image'>>
  pages?: FoundPages
}

export interface ProductInfo {
  id: number
  code: string
  article: string
  partnumber: string
  order: number
  whatis: string
  whatisit: string
  type_prefix: string
  title: string
  variations: string
  price: number  // the site's list price
  cost: number  // the price that the site shows, discounts taken off
  discount: number
  instock: number
  image?: ProductImage
  enabled: boolean
  isnew: boolean
  recomended: boolean
  ws_pack_only: boolean  // a wholesale site sells it in whole packs of pack_factor only, see useSite().site.wholesale
  pack_factor: number
  pack: number  // how many a basket of the site takes at a time: the pack of a product sold in packs there, else 1
  pack_instock: boolean  // whether a whole pack is in stock, any stock when sold singly: whether it can be bought
  sales?: string[]
  sales_notes: string
  shortdescr: string
  rank?: number
  wb_link: string
  ozon_link: string
}

export interface Product {
  id: number
  code: string
  article: string
  partnumber: string
  gtin: string
  gtins: Array<string>
  tnved: string
  enabled: boolean
  title: string
  cost: number
  price: number
  ws_pack_only: boolean
  pct_discount: number
  val_discount: number
  discount: number
  image?: ProductImage
  big_image?: ProductImage
  images: ProductImage[]
  kind?: Array<number>
  categories: Array<CategoryBrief>
  service_life: number
  warranty: number
  extended_warranty: string
  manufacturer_warranty: boolean
  comment_warranty: string

  accessories?: Array<ProductInfo>
  similar?: Array<ProductInfo>
  gifts?: Array<ProductInfo>
  sales?: Array<SalesAction>
  instock: number

  runame: string
  sales_notes: string
  gift: boolean
  merchant: boolean
  wb_link: string
  ozon_link: string
  manufacturer: Manufacturer
  country: Country
  developer_country: Country
  certificate: string
  isnew: boolean
  deshevle: boolean
  recomended: boolean
  absent: boolean
  credit_allowed: boolean
  present: string
  coupon: boolean
  not_for_sale: boolean
  suspend: boolean
  preorder: boolean
  order: number
  opinion: string
  allow_reviews: boolean
  measure: string
  weight: number
  length: number
  width: number
  height: number
  delivery: number
  consultant_delivery_price: number
  spec: string
  descr: string
  state: string
  manuals: string
  stitches: string
  complect: string
  dealertxt: string
  video_url: string
  pack_factor: number
  shortdescr: string
  seodescr: string
  yandexdescr: string
  type_prefix: string
  whatis: string
  whatisit: string
  variations: string

  constituents?: Array<ProductInfo>
  hide_contents: boolean

  fabric_verylite: string
  fabric_lite: string
  fabric_medium: string
  fabric_hard: string
  fabric_veryhard: string
  fabric_stretch: string
  fabric_leather: string
  sm_shuttletype: string
  sm_stitchwidth: string
  sm_stitchlenght: string
  sm_stitchquantity: number
  sm_buttonhole: string
  sm_dualtransporter: string
  sm_platformlenght: string
  sm_freearm: string
  ov_freearm: string
  sm_feedwidth: string
  sm_footheight: string
  sm_constant: string
  sm_speedcontrol: string
  sm_needleupdown: string
  sm_threader: string
  sm_spool: string
  sm_presscontrol: string
  sm_power: number
  sm_light: string
  sm_organizer: string
  sm_autostop: string
  sm_ruler: string
  sm_wastebin: string
  sm_cover: string
  sm_startstop: string
  sm_kneelift: string
  sm_display: string
  sm_advisor: string
  sm_memory: string
  sm_mirror: string
  sm_fix: string
  sm_alphabet: string
  sm_diffeed: string
  sm_easythreading: string
  sm_needles: string
  sm_software: string
  sm_autocutter: string
  sm_maxi: string
  sm_autobuttonhole_bool: boolean
  sm_threader_bool: boolean
  sm_dualtransporter_bool: boolean
  sm_alphabet_bool: boolean
  sm_maxi_bool: boolean
  sm_patterncreation_bool: boolean
  sm_advisor_bool: boolean
  km_class: string
  km_font: string
  km_needles: string
  km_prog: string
  km_rapport: string
  sw_hoopsize: string
  sw_datalink: string
  prom_transporter_type: string
  prom_shuttle_type: string
  prom_speed: string
  prom_needle_type: string
  prom_stitch_lenght: string
  prom_foot_lift: string
  prom_fabric_type: string
  prom_oil_type: string
  prom_weight: number
  prom_cutting: string
  prom_threads_num: string
  prom_power: string
  prom_bhlenght: string
  prom_overstitch_lenght: string
  prom_overstitch_width: string
  prom_stitch_width: string
  prom_needle_width: string
  prom_needle_num: string
  prom_platform_type: string
  prom_button_diaouter: string
  prom_button_diainner: string
  prom_needle_height: string
  prom_stitch_type: string
  prom_autothread: string
}

export interface ProductKind {
  id: number
  name: string
  comparison: string[] // keyof Product
}

export interface ProductStock {
  product: string
  supplier: string
  quantity: number
  correction: number
  reason: string
}

export interface ProductReview {
  id: number
  advantage: string
  disadvantage: string
  comment: string
  weight: number
  user: {
    id: string
    full_name: string
    gravatar: string
  }
  reviewer_name: string
  reviewer_avatar: string
  site: number
  submit_date: string
  is_public: boolean
  rating: {
    value: number
    text: string
  }
}

export interface ProductReviewFormField {
  name: string
  label: string
  id: string
  help: string
  class: string
  widget: string
  required: boolean
  choices?: Array<[string | number, string]>
  attrs?: Record<string, string | number>  // widget attributes, Django sends rows and maxlength as strings
  value?: string | number
}

export type ProductReviewForm = Array<ProductReviewFormField>

// The backend leaves out empty values of the product
export interface BasketItemProduct {
  id: number
  code: string
  title: string
  whatis?: string
  partnumber?: string
  article?: string
  image?: ProductImage
  ws_pack_only: boolean
  pack_factor: number
  pack?: number  // how many the basket takes at a time: its quantity is whole packs of it; missing from older backends
  price: number
  cost: number
  instock: number
}

// A product whose price the user watches: they are told when it costs less than `cost`, until the watch expires
export interface PriceWatch {
  product: BasketItemProduct & { enabled: boolean }
  cost: number
  created: string
  expires: string
}

export type PriceWatchPeriod = '2weeks' | 'month' | '3months' | 'halfyear'

// What is given free with a basket's item, as many as the item has: the order gets it at a discount of 100 %
export interface BasketGift {
  product: BasketItemProduct
  quantity: number
}

export interface BasketItem {
  id: number
  product: BasketItemProduct
  price: number
  quantity: number
  cost: number
  discount: number
  discount_text: string
  gifts?: BasketGift[]  // the basket's total and quantity don't count them; missing from older backends
}

export interface Basket {
  id: number
  items: BasketItem[]
  total: number
  quantity: number
  phone: string
}

export interface OrderInfo {
  id: number
  total: number
  created: string
  status: number
  status_text: string
  payment: number
  paid: boolean
  payable: boolean // whether the buyer can pay the order online now: the backend decides, see orders/{id}/pay/
  receipt_url: string | null // the receipt at the fiscal data operator, once the paid order has it
  in_checkout: boolean // a new order placed from the cart whose checkout steps the buyer hasn't completed
}

export interface OrderItem {
  product: BasketItemProduct
  cost: number
  discount: number
  discount_text: string
  price: number
  product_price: number
  quantity: number
  total: number
}

export interface Order {
  id: number
  created: string
  status: number
  status_text: string
  payment: number
  payment_text: string
  paid: boolean
  payable: boolean // as OrderInfo's
  total: number
  delivery: number
  delivery_text: string
  delivery_price: number
  delivery_tracking_number: string
  delivery_info: string
  delivery_dispatch_date: string | null
  delivery_handing_date: string | null
  delivery_time_from: string | null
  delivery_time_till: string | null
  store: StoreInfo | null
  shipment: OrderShipment | null // where CDEK delivers the order, of delivery 12
  name: string
  phone: string
  email: string
  postcode: string
  city: string
  address: string
  is_firm: boolean
  firm_name: string
  firm_address: string
  firm_details: string
  comment: string
  items: OrderItem[]
  receipt_url: string | null
  in_checkout: boolean // as OrderInfo's
  checkout_completed: string | null
}

// Where CDEK brings the order: a pickup point or parcel locker by its code, or the door of the order's address. Buyers
// choose a parcel locker no more, but orders placed earlier may have one.
export type CdekMode = 'office' | 'postamat' | 'door'
export type CdekChoiceMode = Exclude<CdekMode, 'postamat'>

// The buyer's CDEK choice at checkout, or the CDEK order that staff attached
export interface OrderShipment {
  mode: CdekMode | ''
  point_code: string
  point_address: string
  city_code: number | null
  city: string
  tariff_code: number | null // once the delivery is priced: the order's delivery_price is of this tariff
  period_min: number | null // working days on the way
  period_max: number | null
  cdek_number: string
}

// A way of delivery that the order's site offers at checkout, without a price: the managers agree on it, or CDEK's are
// in CdekQuotes
export interface DeliveryOption {
  delivery: number
  title: string
  description?: string
  stores: StoreInfo[] // where the order can be picked up, of pickup (delivery 3)
  cdek: boolean // the buyer chooses a CDEK pickup point or the door
  notice: string // why only a manager can price CDEK's delivery of the order; empty when CdekQuotes has the prices
}

// Where CDEK brings the order, by its codes: the point is for the pickup point only
export interface CdekPlace {
  mode: CdekChoiceMode
  city_code: number
  point_code?: string
}

// CDEK's delivery to a place: the cheapest tariff and the fastest, one when it is both. A price is null for a payment
// that the order can't have there.
export interface CdekTariff {
  tariff_code: number
  price_card: number | null // paid by card on the site once managers have collected the order
  price_cod: number | null // paid on delivery
  period_min: number // working days on the way
  period_max: number
}

export interface CdekQuotes {
  tariffs: CdekTariff[] // empty when only a manager can price the delivery
  notice: string // what to tell the buyer then
}

// The buyer's choice of the delivery: one of the options, with the store of pickup or where CDEK brings the order, and
// one of its tariffs with the payment when it has the prices
export interface DeliveryChoice extends Partial<CdekPlace> {
  delivery: number
  store?: number
  tariff_code?: number
  payment?: number
}

export interface CdekCity {
  code: number
  name: string // with its region
}

export interface CdekPoint {
  code: string
  mode: 'office'
  name: string
  city_code: number
  city: string
  postal_code: string
  address: string
  work_time: string
  note: string // how to find it
  latitude: number | null
  longitude: number | null
}

// What one of a store assistant's stores has of a product to reserve: its supplier's stock less open reservations
export interface ReserveAvailability {
  store: StoreInfo
  available: number
}

// A store assistant's reservation of a product for a customer, see createReservation
export interface ReserveRequest {
  product: number
  quantity: number
  name: string  // the customer's
  phone: string  // the customer's, +7 and ten digits
  date: string  // YYYY-MM-DD, when the customer collects it
  store?: number  // needed only for an assistant of several stores
}

// An order reserved at one of the store assistant's stores, see loadReservations
export interface Reservation {
  id: number
  created: string
  name: string  // the customer's
  phone: string  // the customer's
  total: number
  delivery_handing_date: string | null  // YYYY-MM-DD, when the customer collects it
  items: ReservationItem[]
}

// A reserved product at the price and discount fixed in the order when it was reserved
export interface ReservationItem {
  product: {
    id: number
    code: string
    title: string
    whatis?: string
    article?: string
  }
  product_price: number
  quantity: number
  discount: number
  discount_text: string
  price: number  // the item's sum with the discount
}

// One of the store assistant's stores and the orders reserved there
export interface StoreReservations {
  store: StoreInfo
  orders: Reservation[]
}

// How a store assistant closes a reservation: the customer has collected it, or it is canceled
export type ReservationOutcome = 'done' | 'canceled'

export interface Manufacturer {
  id: number
  code: string
  name: string
  machinemaker: boolean
  accessorymaker: boolean
  logo: string
  logo_width?: number
  logo_height?: number
}

export interface Country {
  id: number
  name: string
  enabled: boolean
}

export interface City {
  id: number
  country: Country
  name: string
  latitude: number | undefined
  longitude: number | undefined
  code: string
  region: number
}

export interface StoreImage {
  image: string
  image_width: number
  image_height: number
  kind: string
  order: number
}

export interface StoreInfo {
  id: number
  city: City
  phones: string[]
  address: string
  address2: string
  phone: string
  phone2: string
  name: string
  pickuponly: boolean
  publish: boolean
  marketplace: boolean
  lottery: boolean
  description: string
  latitude?: number
  longitude?: number
  postcode: string
  url: string
  email: string
  hours: string
  logo: string
  payment_cash: boolean
  payment_visa: boolean
  payment_master: boolean
  payment_mir: boolean
  payment_credit: boolean
}

export interface Store extends StoreInfo {
  images: Array<StoreImage>
}

export interface ServiceCenter {
  id: number
  city: City
  address: string
  phone: string
  latitude?: number
  longitude?: number
}

export interface SalesAction {
  id: number
  name: string
  slug: string
  show_products: boolean
  notice: string
  brief: string
  description: string
  image: string | undefined
  image_width: number | undefined
  image_height: number | undefined
}

export interface Serial {
  number: string
  approved: boolean
  purchase_date?: string
  product?: unknown
  order?: unknown
}

export interface AnonymousUser {
  id: null
  is_anonymous: true
  name: undefined
}

export interface UserInfo {
  id: number
  full_name: string
  gravatar: string
}

export interface User {
  id: number
  is_anonymous?: false  // only the anonymous user has it
  phone: string
  name: string
  full_name: string
  gravatar: string
  username: string
  email: string
  email_verified: boolean  // mail goes only to a confirmed address
  phone_verified: boolean  // false for an account created at checkout until a code sent to the phone comes back
  postcode: string
  city: string
  address: string
  discount: number
  bonuses: number
  expiring_bonuses: number
  expiration_date: string | null
  permanent_password: boolean
  last_login: string | null
  date_joined: string
  is_staff: boolean  // staff may have any page rendered again, see /api/revalidate
  store_assistant?: boolean  // reserves products at their store, see orders/reserve/; missing for older backends
}

export interface UserEdit {
  name: string
  phone: string
  email: string
  address: string
  username: string
  code?: string  // from SMS, a new phone is saved only with it
}

export type UserEditField = Exclude<keyof UserEdit, 'code'>

// Answer to registration or a phone change without the code: nothing is saved, a code is sent to the phone
export interface PhoneCodeSent {
  phone: string
  retry_after: number
  attempts_left: number
}

export interface UserFormField {
  name: UserEditField
  label: string
  id: string
  required: boolean
  help?: string
}

export type UserForm = Array<UserFormField>

export interface UserCheck {
  phone: string
  permanent_password: boolean
  retry_after: number
  attempts_left: number
}

export interface UserBonus {
  value: number
  is_fresh: boolean
  is_undefined: boolean
  is_updating: boolean
}

export interface FlatPageInfo {
  url: string
  title: string
}

export interface FlatPage {
  id: number
  url: string
  title: string
  content: string
  template_name: string
  enable_comments: boolean
  registration_required: boolean
}

export interface Site {
  id: number
  url_prefix: string
  title: string
  description: string
  phone: string
  city?: City
  wholesale?: boolean // products sold in packs only are ordered in whole packs; missing from older backends
  metrika_counter?: number // the site's Yandex Metrika counter, missing when its profile has none
}

export interface Advert {
  id: number
  name: string
  place: string
  categories: number[]
  image: string | null
  big_image: string | null
  content: string
  order: number
}

export interface News {
  id: number
  title: string
  image: string | null
  image_width: number | null
  image_height: number | null
  content: string
  publish_date: string
}

interface ForumOpinion {
  id: number
  post: string
  text: string
}

interface ForumThreadBase {
  id: number
  title: string
  mtime?: string | null
}

export interface ForumThread extends ForumThreadBase {
  opinions: ForumOpinion[]
}

export interface ForumTopic {
  id: number
  title: string
  threads: ForumThreadBase[]
}

export interface Integration {
  id: number
  name: string
  code: string
  enabled: boolean
  output_template?: string  // the feed's template in templates/xml/, without .ejs; none means no feed
  output_all: boolean
  output_paged: boolean
  output_available: boolean
  output_with_images: boolean
  output_stock: boolean
  output_skip_categories: boolean
  uses_api: boolean
  uses_boxes: boolean
  settings?: JSONValue
  admin_user_fields?: JSONValue
  source_site: number
  target_site: number
  seller?: number
  buyer?: number
  wirehouse?: number
}

export interface IntegrationProduct {
  id: number
  code: string
  article: string
  partnumber: string
  whatisit: string
  title: string
  price: number
  enabled: boolean
  stock?: number  // only when the integration outputs stock
}

interface BlogEntryBase {
  author: UserInfo
  urls: {
    canonical: string
    short: string
  }
  tags: Array<string>
}

export interface BlogEntryNavigation extends BlogEntryBase {
  title: string
}

export interface BlogEntryInfo extends BlogEntryBase {
  id: number
  title: string
  slug: string
  publication_date: string
  created: string
  modified: string
  content: {
    preview: string
    total_words: number
    remaining_words: number
    remaining_percent: number
  }
  image: string
  image_width?: number
  image_height?: number
  image_caption: string
  related: Array<number>
  featured: boolean
  categories: Array<number>
  tags: Array<string>
}

export interface BlogEntry extends BlogEntryBase {
  id: number
  title: string
  slug: string
  publication_date: string
  created: string
  modified: string
  content: string
  image: string
  image_width?: number
  image_height?: number
  image_caption: string
  related: Array<number>
  featured: boolean
  categories: Array<number>
  tags: Array<string>
  navigation: {
    previous: BlogEntryNavigation | null
    next: BlogEntryNavigation | null
  }
}

export interface BlogTag {
  name: string
  count: number
}

export interface BlogCloudTag {
  name: string
  count: number
  weight: number
}

export interface BlogCategory {
  id: number
  title: string
  slug: string
  count: number
}