export const passwordHint = 'Use at least 8 characters with an uppercase letter, a lowercase letter, a number and a special character.'

// HTML patterns match the entire value. Keep character classes aligned with Django.
export const newPasswordRules = {
  required: true,
  minLength: 8,
  pattern: String.raw`(?=.*\p{Uppercase})(?=.*\p{Lowercase})(?=.*\p{Nd})(?=.*[\p{P}\p{S}]).{8,200}`,
  title: passwordHint,
  'aria-describedby': 'password-rules',
}
