import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'

import { MotionConfig, MotionGlobalConfig } from 'motion/react'

import { App } from './App'
import './styles.css'

const rm = window.matchMedia('(prefers-reduced-motion: reduce)')
MotionGlobalConfig.instantAnimations = rm.matches
rm.addEventListener('change', (e) => (MotionGlobalConfig.instantAnimations = e.matches))

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <MotionConfig reducedMotion="never">
      <App />
    </MotionConfig>
  </StrictMode>,
)
