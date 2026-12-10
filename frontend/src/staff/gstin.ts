// The GSTIN checks of api/billing/gstin.py, for errors while typing. The API and the database
// repeat them; this proves a number is well formed, not that the registration is active.
const ALPHABET = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'
const SELLER = /^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/

// The 15th character for the first 14: "Luhn mod 36".
export function gstinCheckChar(first14: string): string {
  let total = 0
  for (let position = 1; position <= 14; position += 1) {
    const product = ALPHABET.indexOf(first14[position - 1]) * (position % 2 === 0 ? 2 : 1)
    total += Math.floor(product / 36) + (product % 36)
  }
  return ALPHABET[(36 - (total % 36)) % 36]
}

// What is wrong with a seller's GSTIN, in words for the form; '' when it is fine.
export function gstinProblem(gstin: string, stateCode: string): string {
  if (!SELLER.test(gstin)) return 'A GSTIN has 15 characters: 2 digits, the 10-character PAN, an entity character, Z and a check character.'
  if (gstin[14] !== gstinCheckChar(gstin)) return 'This GSTIN\'s check character does not match. Check it for a typing mistake.'
  if (stateCode && gstin.slice(0, 2) !== stateCode) return 'The first two digits of the GSTIN must be the state code of the outlet\'s address.'
  return ''
}
