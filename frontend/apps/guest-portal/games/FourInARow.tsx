import type { MatchView, Side } from './types'

const DISCS: Record<Side, string> = { A: 'Filled disc', B: 'Ring' }

export default function FourInARow({ view, busy, onDrop }: {
  view: MatchView; busy: boolean; onDrop: (column: number) => void
}) {
  const grid = view.grid || []
  const canDrop = !busy && view.status === 'PLAYING' && view.turn === view.you.player_id
  return <section className="four-game" aria-label="Four in a Row">
    {view.your_side && <p>Your pieces are {view.your_side === 'A' ? 'filled discs' : 'rings'}.</p>}
    {view.status === 'PLAYING' && <div className="four-columns" aria-label="Choose a column">
      {grid[0]?.map((top, column) => <button className="games-button" type="button" key={column}
        aria-label={`Drop in column ${column + 1}`} disabled={!canDrop || top !== null} onClick={() => onDrop(column)}>{column + 1}</button>)}
    </div>}
    <table aria-label="Four in a Row board">
      <thead><tr>{grid[0]?.map((_, column) => <th scope="col" key={column}>{column + 1}</th>)}</tr></thead>
      <tbody>{grid.map((row, i) => <tr key={i}>{row.map((disc, j) => <td key={j}>
        <span className={`four-cell ${disc === 'A' ? 'filled' : disc === 'B' ? 'ring' : ''}`}
          role="img" aria-label={disc ? DISCS[disc] : 'Empty'} />
      </td>)}</tr>)}</tbody>
    </table>
  </section>
}
