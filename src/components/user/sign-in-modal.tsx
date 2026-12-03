import { useState } from 'react'

import { Tabs } from '@base-ui/react/tabs'
import { IconLockOpen, IconUser } from '@tabler/icons-react'

import { Modal, ModalHeader, ModalBody } from '@/components/ui/modal'
import { tabClass } from '@/components/ui/nav'
import LoginForm from '@/components/user/login-form'
import RegistrationForm from '@/components/user/registration-form'

interface SignInModalProps {
  ctx: string
  show: boolean
  onHide: () => void
}

const tabIcon = { size: 18, stroke: 1.5, className: 'me-2' }

export default function SignInModal({ ctx: modalCtx, show, onHide }: SignInModalProps) {
  const [key, setKey] = useState('signin')

  return (
    <Modal show={show} onHide={onHide}>
      <Tabs.Root value={key} onValueChange={(value) => setKey(value)}>
        <ModalHeader>
          <Tabs.List className="-mx-5 -mt-[.3125rem] -mb-4 flex">
            <Tabs.Tab value="signin" className={tabClass}>
              <IconLockOpen {...tabIcon} />
              Вход
            </Tabs.Tab>
            <Tabs.Tab value="signup" className={tabClass}>
              <IconUser {...tabIcon} />
              Регистрация
            </Tabs.Tab>
          </Tabs.List>
        </ModalHeader>
        <ModalBody>
          {/* Base UI hides the previous panel only after its exit animation, so both forms would show for a frame */}
          <Tabs.Panel value="signin" keepMounted hidden={key !== 'signin'}>
            <LoginForm embedded={modalCtx} ctx="login" hideModal={onHide} />
          </Tabs.Panel>
          <Tabs.Panel value="signup" keepMounted hidden={key !== 'signup'}>
            {/* the user is signed in when it completes */}
            <RegistrationForm embedded={modalCtx} onComplete={onHide} />
          </Tabs.Panel>
        </ModalBody>
      </Tabs.Root>
    </Modal>
  )
}
