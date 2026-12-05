import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'

import { favoriteKeys, loadFavorites, addToFavorites, removeFromFavorites } from '@/lib/queries'
import { storefront } from '@/storefront'

const noFavorites: number[] = []

export default function useFavorites() {
  const queryClient = useQueryClient()

  // Anyone has favorites: the backend keeps an anonymous visitor's in the session and adds them to the account on sign-in.
  // A storefront without them doesn't ask for them.
  // Initial data would count as fresh under the App Router client's default staleTime (a minute, see query-client.ts)
  // and skip the first request,
  // so the list is empty until it is loaded and isSuccess tells that it is
  const { data: favorites = noFavorites, isSuccess, isLoading, isError } = useQuery({
    queryKey: favoriteKeys.details(),
    queryFn: () => loadFavorites(),
    enabled: storefront.favorites,
  })

  const addToFavoritesMutation = useMutation({
    mutationFn: (productId: number) => addToFavorites(productId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: favoriteKeys.all })
    },
    meta: { errorTitle: 'Товар не добавлен в избранное' },
  })
  const removeFromFavoritesMutation = useMutation({
    mutationFn: (productId: number) => removeFromFavorites(productId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: favoriteKeys.all })
    },
    meta: { errorTitle: 'Товар не удалён из избранного' },
  })

  const favoritize = (productId: number) => {
    addToFavoritesMutation.mutate(productId)
  }

  const unfavoritize = (productId: number) => {
    removeFromFavoritesMutation.mutate(productId)
  }

  return { favorites, favoritize, unfavoritize, isSuccess, isLoading, isError }
}
