import React, { useState } from 'react'
import './Text.less'

interface TextProps {
  text: string
  tooltip?: string
  tooltipClassName?: string
  side?: 'top' | 'bottom' | 'left' | 'right'
  className?: string
  onClick?: () => void
}

const Text: React.FC<TextProps> = ({
  text,
  tooltip,
  tooltipClassName = '',
  side = 'left',
  className = '',
  onClick
}) => {
  const [showTooltip, setShowTooltip] = useState(false)

  return (
    <span
      className={`text-component ${className}`}
      onClick={onClick}
      onMouseEnter={() => tooltip && setShowTooltip(true)}
      onMouseLeave={() => setShowTooltip(false)}
    >
      <span className="text-content">{text}</span>
      {tooltip && showTooltip && (
        <div className={`text-tooltip text-tooltip-${side} ${tooltipClassName}`}>
          {tooltip}
        </div>
      )}
    </span>
  )
}

export default Text
