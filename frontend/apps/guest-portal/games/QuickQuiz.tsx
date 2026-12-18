import type { MatchView, Side } from './types'

export default function QuickQuiz({ view, seconds, busy, onAnswer }: {
  view: MatchView; seconds: number | null; busy: boolean; onAnswer: (answer: number, round: number) => void
}) {
  const { question, round } = view
  if (!question || !round) return null
  const reveal = view.phase === 'REVEAL'
  const voted = view.your_choice != null
  return <div className="quiz-question" data-testid="quiz-question">
    <div className="quiz-meta"><span>{view.game === 'QUIZ_DUEL' && round > 5 ? `Sudden death · Question ${round - 5} of 3` : `Question ${round} of ${view.rounds}`}</span>
      {seconds != null && <span>{seconds}s</span>}
    </div>
    <h3>{question.text}</h3>
    <div className="quiz-options" aria-label="Answers">
      {question.options.map((option, index) => <button
        className="games-button" type="button" key={option}
        aria-pressed={view.your_choice === index}
        disabled={busy || !view.you.joined || voted || reveal}
        onClick={() => onAnswer(index, round)}>
        {option}{reveal && view.correct === index && ' · correct'}
      </button>)}
    </div>
    <p role="status">{reveal ? `Correct answer: ${question.options[view.correct ?? 0]}`
      : voted ? 'Answer locked in' : `${view.answered?.length ?? 0} of ${view.players.length} answered`}</p>
    {view.teams && <ul className="games-scores" aria-label="Team scores">{(['A', 'B'] as Side[]).map(side => {
      const team = view.teams![side]
      const teamAnswer = view.team_choices?.[side]
      return <li key={side}><div><strong>{view.team_names?.[side]}{side === view.your_team && ' (your team)'}</strong>
        <small>{reveal ? teamAnswer == null ? 'No answer' : question.options[teamAnswer] : `${team.answered} of ${team.players} answered`}</small></div>
        <strong>{team.score}</strong></li>
    })}</ul>}
    {view.teams && !reveal && !!Object.keys(view.choices || {}).length && <ul className="quiz-team-answers" aria-label="Your team’s votes">
      {view.players.filter(player => view.choices?.[player.player_id] != null).map(player => <li key={player.player_id}>
        {player.nickname} · {question.options[view.choices![player.player_id]]}
      </li>)}
    </ul>}
  </div>
}
