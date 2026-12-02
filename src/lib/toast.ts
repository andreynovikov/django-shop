import { Toast } from '@base-ui/react/toast'

// The site's toasts, shown by the storefront's Toast.Provider in providers.tsx. Outside React too: the query client
// reports failed mutations with them, see query-client.ts.
export const toastManager = Toast.createToastManager()
