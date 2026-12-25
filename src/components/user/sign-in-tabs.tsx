import { ReactNode, useState } from 'react'

import { Tabs } from '@base-ui/react/tabs'
import { IconLockOpen, IconUser } from '@tabler/icons-react'

import { ModalHeader, ModalBody } from '@/components/ui/modal'
import { tabClass } from '@/components/ui/nav'
import LoginForm from '@/components/user/login-form'
import RegistrationForm from '@/components/user/registration-form'

interface SignInTabsProps {
  ctx: string  // the ID prefix of the forms' inputs
  onComplete?: () => void  // the user is signed in; not needed where a dialog then shows something else
  children?: ReactNode  // above the forms: what signing in is for
}

const tabIcon = { size: 18, stroke: 1.5, className: 'me-2' }

// The contents of a Modal that signs the visitor in or registers them
export default function SignInTabs({ ctx, onComplete, children }: SignInTabsProps) {
  const [key, setKey] = useState('signin')

  return (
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
        {children}
        {/* Base UI hides the previous panel only after its exit animation, so both forms would show for a frame */}
        <Tabs.Panel value="signin" keepMounted hidden={key !== 'signin'}>
          <LoginForm embedded={ctx} ctx="login" hideModal={onComplete} />
        </Tabs.Panel>
        <Tabs.Panel value="signup" keepMounted hidden={key !== 'signup'}>
          {/* the user is signed in when it completes */}
          <RegistrationForm embedded={ctx} onComplete={onComplete} />
        </Tabs.Panel>
      </ModalBody>
    </Tabs.Root>
  )
}
