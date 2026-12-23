// Match Django's character checks and count Unicode code points, not UTF-16 units.
export function passwordChecks(value: string) {
  const length = Array.from(value).length
  return [
    { label: '8–200 characters', met: length >= 8 && length <= 200 },
    { label: 'Uppercase letter', met: /\p{Uppercase}/u.test(value) },
    { label: 'Lowercase letter', met: /\p{Lowercase}/u.test(value) },
    { label: 'Number', met: /\p{Nd}/u.test(value) },
    { label: 'Special character', met: /[\p{P}\p{S}]/u.test(value) },
  ]
}
