export type Callback = { razorpay_order_id: string; razorpay_payment_id: string; razorpay_signature: string }
type CheckoutOptions = { key: string; order_id: string; amount: number; currency: string; name: string
  handler: (result: Callback) => void; modal: { ondismiss: () => void } }
type Gateway = new (options: CheckoutOptions) => { open: () => void; on: (event: string, callback: () => void) => void }
type ProviderWindow = Window & { Razorpay?: Gateway }

let script: Promise<Gateway> | undefined
export function loadGateway(): Promise<Gateway> {
  const provider = (window as ProviderWindow).Razorpay
  if (provider) return Promise.resolve(provider)
  if (script) return script
  script = new Promise<Gateway>((resolve, reject) => {
    const element = document.createElement('script')
    const fail = () => {
      window.clearTimeout(timeout)
      element.remove()
      reject(new Error('Checkout could not load. Try again or ask the restaurant to help.'))
    }
    const timeout = window.setTimeout(fail, 15000)
    element.src = 'https://checkout.razorpay.com/v1/checkout.js'
    element.async = true
    element.onload = () => {
      window.clearTimeout(timeout)
      const loaded = (window as ProviderWindow).Razorpay
      if (loaded) resolve(loaded)
      else fail()
    }
    element.onerror = fail
    document.head.appendChild(element)
  }).catch(error => { script = undefined; throw error })
  return script
}
