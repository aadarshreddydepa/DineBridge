import type { MatchView } from './types'

// The board is a grid of buttons: no canvas, no library. Each card says what it is in words, so
// the game can be played with a screen reader, a keyboard or a switch.
export default function Pairs({ view, busy, onFlip }: { view: MatchView; busy: boolean; onFlip: (cell: number) => void }) {
  const cards = view.cards || []
  const myTurn = view.status === 'PLAYING' && view.turn === view.you.player_id
  const revealing = view.reveal_until != null
  return <div className="pairs-board" role="group" aria-label="Pairs board" data-testid="pairs-board" data-my-turn={myTurn ? '1' : '0'}>
    {cards.map((card, cell) => {
      const label = card.s === 'down' ? `Card ${cell + 1}, face down` : `Card ${cell + 1}, ${card.f}${card.s === 'matched' ? ', matched' : ''}`
      return <button type="button" key={cell} className={`pairs-card ${card.s}`} aria-label={label} data-testid="pairs-card" data-state={card.s}
        disabled={card.s !== 'down' || !myTurn || revealing || busy} onClick={() => onFlip(cell)}>
        <span aria-hidden="true">{card.s === 'down' ? '?' : card.f}</span>
      </button>
    })}
  </div>
}
