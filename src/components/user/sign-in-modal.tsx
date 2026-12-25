import { Modal } from '@/components/ui/modal'
import SignInTabs from '@/components/user/sign-in-tabs'

interface SignInModalProps {
  ctx: string
  show: boolean
  onHide: () => void
}

export default function SignInModal({ ctx, show, onHide }: SignInModalProps) {
  return (
    <Modal show={show} onHide={onHide}>
      <SignInTabs ctx={ctx} onComplete={onHide} />
    </Modal>
  )
}
