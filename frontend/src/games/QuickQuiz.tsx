import type { MatchView } from './types'

export default function QuickQuiz({ view, seconds, busy, onAnswer }: {
  view: MatchView; seconds: number | null; busy: boolean; onAnswer: (answer: number, round: number) => void
}) {
  const { question, round } = view
  if (!question || !round) return null
  const reveal = view.phase === 'REVEAL'
  const voted = view.your_choice != null
  return <div className="quiz-question" data-testid="quiz-question">
    <div className="quiz-meta"><span>Question {round} of {view.rounds}</span>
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
  </div>
}
