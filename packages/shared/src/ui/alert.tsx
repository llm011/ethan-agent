import * as React from "react"
import { Alert as PrismAlert } from "@llm011/prism-ui/react/alert"

import { cn } from "../lib/utils"

type AlertProps = React.ComponentProps<typeof PrismAlert>

function Alert({ className, ...props }: AlertProps) {
  return (
    <PrismAlert
      data-slot="alert"
      className={cn("eth-prism-alert", className)}
      {...props}
    />
  )
}

function AlertTitle({
  className,
  ...props
}: React.ComponentProps<typeof PrismAlert.Title>) {
  return (
    <PrismAlert.Title
      data-slot="alert-title"
      className={cn("eth-prism-alert__title", className)}
      {...props}
    />
  )
}

function AlertDescription({
  className,
  ...props
}: React.ComponentProps<typeof PrismAlert.Description>) {
  return (
    <PrismAlert.Description
      data-slot="alert-description"
      className={cn("eth-prism-alert__description", className)}
      {...props}
    />
  )
}

export { Alert, AlertTitle, AlertDescription }
