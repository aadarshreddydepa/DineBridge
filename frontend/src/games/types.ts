// What the games routes return. A view is one player's picture of a match: it never holds a card
// that is face down, the seed, or anything of another table.
export type Side = 'A' | 'B'
export type Card = { s: 'down' | 'open' | 'matched'; f?: string }
export type MatchStatus = 'LOBBY' | 'PLAYING' | 'PAUSED' | 'ENDED'
export interface MatchPlayer { player_id: string; nickname: string; score: number; away: boolean }
export type Challenge = { id: string; team_name: string; players: number; expires_at: number }
export interface MatchView {
  match_id: string
  game: 'PAIRS' | 'FOUR_IN_A_ROW' | 'QUICK_QUIZ' | 'QUIZ_DUEL'
  mode: 'TABLE' | 'VERSUS'
  status: MatchStatus
  seq: number
  server_now: number
  deadline_at: number | null
  paused_until: number | null
  pauses_left: number
  players: MatchPlayer[]
  you: { player_id: string; joined: boolean }
  limits: { min: number; max: number }
  result?: { reason: string; winners: string[]; scores: Record<string, number>; turns: number; winning_team?: Side | null }
  round?: number
  rounds?: number
  phase?: 'QUESTION' | 'REVEAL'
  question?: { text: string; options: string[] }
  your_choice?: number | null
  answered?: string[]
  choices?: Record<string, number>
  correct?: number
  your_team?: Side
  team_names?: Record<Side, string>
  ready_counts?: Record<Side, number>
  teams?: Record<Side, { players: number; answered: number; score: number }>
  team_choices?: Record<Side, number | null>
  cards?: Card[]
  grid?: (Side | null)[][]
  side_to_move?: Side | null
  your_side?: Side | null
  turn?: string | null
  open?: number[]
  reveal_until?: number | null
  turns?: number
}
export type GamesSummary =
  | { enabled: false; reason: 'DISABLED' | 'QUIET_HOURS' | 'PAUSED' | 'NO_VISIT' | 'TABLE_BLOCKED'; message: string }
  | {
    enabled: true
    server_now: number
    me: { player_id: string; nickname: string }
    table: { players: { player_id: string; nickname: string }[] }
    catalogue: { game: string; min: number; max: number }[]
    match: MatchView | null
    versus: { enabled: boolean; challenge: Challenge | null; challenges?: Challenge[] }
  }
export type Signal =
  | { t: 'open' } | { t: 'table' } | { t: 'lobby' }
  | { t: 'match'; m: string; seq: number }
  | { t: 'react'; m: string; p: string; e: string }
  | { t: 'end'; m?: string; why: string }
export const REACTIONS: { code: string; picture: string; label: string }[] = [
  { code: 'clap', picture: '👏', label: 'Clap' }, { code: 'laugh', picture: '😂', label: 'Laugh' },
  { code: 'wow', picture: '😮', label: 'Wow' }, { code: 'party', picture: '🎉', label: 'Party' },
  { code: 'thumbs', picture: '👍', label: 'Thumbs up' },
]
