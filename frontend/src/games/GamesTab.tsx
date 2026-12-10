import { useCallback, useEffect, useRef, useState } from 'react'
import { games, GameError } from './api'
import { useGameStream } from './useGameStream'
import Pairs from './Pairs'
import FourInARow from './FourInARow'
import QuickQuiz from './QuickQuiz'
import { REACTIONS, type GamesSummary, type MatchView, type Signal } from './types'
import './games.css'

const GAME_NAMES: Record<string, string> = { PAIRS: 'Pairs', FOUR_IN_A_ROW: 'Four in a Row', QUICK_QUIZ: 'Quick Quiz' }
const ENDINGS: Record<string, string> = {
  FINISHED: '', ABANDONED: 'Everyone left the game.', EXPIRED: 'The game ran out of time.',
  VISIT_CLOSED: 'Thanks for playing!', SWITCHED_OFF: 'Games are taking a break.', STAFF_ENDED: 'The restaurant has ended this game.',
}

// The Play tab: who is at the table, the table's game if it has one, and the game itself.
// Nothing here is authoritative. The screen shows the last view the server gave it, asks again on
// every signal and after every action of its own, and sends one tick when a countdown runs out.
export default function GamesTab() {
  const [summary, setSummary] = useState<GamesSummary | null>(null)
  const [view, setView] = useState<MatchView | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [naming, setNaming] = useState(false)
  const [draft, setDraft] = useState('')
  const [nameError, setNameError] = useState('')
  const [dismissed, setDismissed] = useState('')
  const [reactions, setReactions] = useState<Record<string, string>>({})
  const [seconds, setSeconds] = useState<number | null>(null)
  const offset = useRef(0)            // server clock minus this phone's clock, in seconds
  const viewRef = useRef<MatchView | null>(null)
  const ticked = useRef('')           // the deadline a tick was already sent for

  const show = useCallback((next: MatchView | null) => {
    // Never go back to an older picture of the same match.
    if (next && viewRef.current && next.match_id === viewRef.current.match_id && next.seq < viewRef.current.seq) return
    if (next) offset.current = next.server_now - Date.now() / 1000
    viewRef.current = next
    setView(next)
  }, [])
  const load = useCallback(async () => {
    try {
      const latest = await games.summary()
      setSummary(latest); setError('')
      show(latest.enabled ? latest.match : null)
    } catch (failure) {
      const refused = failure as GameError
      setError(refused.code === 'GAMES_BUSY' ? 'Games are busy. Try again in a few minutes.' : refused.status === 401 ? 'Thanks for playing!' : 'Games are taking a break.')
    }
  }, [show])
  const refetch = useCallback(async (id: string) => {
    try { show(await games.view(id)) } catch { void load() }
  }, [load, show])

  const onSignal = useCallback((signal: Signal) => {
    if (signal.t === 'open' || signal.t === 'table' || signal.t === 'end') void load()
    else if (signal.t === 'match') { if (!viewRef.current || viewRef.current.match_id !== signal.m || signal.seq > viewRef.current.seq) void refetch(signal.m) }
    else if (signal.t === 'react') {
      const picture = REACTIONS.find(each => each.code === signal.e)?.picture
      if (!picture) return
      setReactions(current => ({ ...current, [signal.p]: picture }))
      window.setTimeout(() => setReactions(current => { const next = { ...current }; if (next[signal.p] === picture) delete next[signal.p]; return next }), 2000)
    }
  }, [load, refetch])
  const enabled = summary?.enabled === true
  const streamStatus = useGameStream(enabled ? '/api/v1/games/stream' : null, onSignal)
  const live = streamStatus === 'live'

  useEffect(() => { void load() }, [load])
  // While the stream is live the screen does not poll. Without it (or while games are off, to see
  // them come back) it asks every few seconds.
  useEffect(() => {
    if (live) return
    const timer = window.setInterval(() => { if (!document.hidden) void load() }, enabled ? 5000 : 20000)
    return () => window.clearInterval(timer)
  }, [live, enabled, load])

  // The countdown: the server's deadline and the offset measured when the view arrived. This
  // phone's clock decides nothing; when the countdown ends it asks the server once (tick).
  const deadline = view?.status === 'PAUSED' ? view.paused_until : view?.deadline_at ?? null
  useEffect(() => {
    if (deadline == null || !view) { setSeconds(null); return }
    const left = () => deadline - (Date.now() / 1000 + offset.current)
    const update = () => setSeconds(Math.max(0, Math.ceil(left())))
    update()
    const every = window.setInterval(update, 1000)
    const key = `${view.match_id}:${deadline}`
    const at = window.setTimeout(() => {
      if (ticked.current === key) return
      ticked.current = key
      games.act(view.match_id, 'tick', view.seq).then(show).catch(() => void load())
    }, Math.max(0, left() * 1000) + 200)
    return () => { window.clearInterval(every); window.clearTimeout(at) }
  }, [deadline, view?.match_id, view?.seq]) // eslint-disable-line react-hooks/exhaustive-deps

  async function run(action: () => Promise<MatchView>) {
    setBusy(true); setNotice('')
    try { show(await action()) } catch (failure) {
      const refused = failure as GameError
      if (refused.view) show(refused.view)
      if (refused.code === 'STALE_SEQ') { /* the view just shown is the answer */ }
      else if (refused.code === 'ILLEGAL_MOVE') setNotice(refused.why === 'NOT_YOUR_TURN' ? 'It is not your turn.' : 'That move is not allowed right now.')
      else if (refused.code === 'TABLE_IN_MATCH' || refused.code === 'MATCH_ENDED' || refused.code === 'GAMES_OFF') void load()
      else setNotice(refused.status === 429 ? 'Slow down a little.' : refused.message)
    } finally { setBusy(false) }
  }
  async function saveName(action: () => Promise<{ nickname: string }>) {
    setNameError('')
    try { await action(); setNaming(false); setDraft(''); await load() } catch (failure) {
      setNameError((failure as GameError).status === 429 ? 'You have changed your name a lot. Try again later.' : 'Please pick a different name.')
    }
  }

  if (error) return <section className="games-page" data-testid="games-tab"><p className="games-off" role="status">{error}</p></section>
  if (!summary) return <section className="games-page" data-testid="games-tab"><p className="games-off">Loading games…</p></section>
  if (!summary.enabled) return <section className="games-page" data-testid="games-tab"><h1>Play</h1><p className="games-off" role="status" data-testid="games-off">{summary.message}</p></section>

  const me = summary.me
  const names = Object.fromEntries(summary.table.players.map(player => [player.player_id, player.nickname]))
  const shown = view && view.match_id !== dismissed ? view : null
  const turnName = shown?.turn ? (shown.turn === me.player_id ? 'Your turn' : `${names[shown.turn] || 'Someone'}'s turn`) : ''
  const winners = shown?.result?.winners || []

  return <section className="games-page" data-testid="games-tab">
    <h1>Play</h1>
    <div className="games-me">
      {naming ? <form className="games-name-form" onSubmit={event => { event.preventDefault(); void saveName(() => games.nickname(draft)) }}>
        <label htmlFor="games-nickname">Your name at this table</label>
        <input id="games-nickname" data-testid="nickname-input" value={draft} maxLength={12} autoComplete="off" autoCapitalize="words" onChange={event => setDraft(event.target.value)} />
        <div className="games-row">
          <button type="submit" className="games-button primary" disabled={draft.trim().length < 2}>Save</button>
          <button type="button" className="games-button" onClick={() => void saveName(games.suggest)}>Suggest one</button>
          <button type="button" className="games-button" onClick={() => { setNaming(false); setNameError('') }}>Cancel</button>
        </div>
        {nameError && <p className="games-error" role="alert">{nameError}</p>}
      </form> : <p>You are <strong data-testid="my-nickname">{me.nickname}</strong> <button type="button" className="games-button small" onClick={() => { setDraft(''); setNaming(true) }}>Change</button></p>}
      <p className="games-fineprint">Nicknames are shown to your table and disappear when you leave.</p>
    </div>

    {!shown && <div className="games-lobby">
      <h2>At your table</h2>
      <ul className="games-players" data-testid="table-players">{summary.table.players.map(player => <li key={player.player_id}>{player.nickname}{player.player_id === me.player_id ? ' (you)' : ''}</li>)}</ul>
      {summary.catalogue.length === 0 && <p className="games-off">No games are on offer right now.</p>}
      {summary.catalogue.map(entry => <button type="button" key={entry.game} className="games-button primary wide" data-testid={`start-${entry.game}`} disabled={busy} onClick={() => { setDismissed(''); void run(() => games.create(entry.game)) }}>Play {GAME_NAMES[entry.game] || entry.game}</button>)}
    </div>}

    {shown && <div className="games-match" data-testid="match" data-status={shown.status} data-seq={shown.seq}>
      <h2>{GAME_NAMES[shown.game] || shown.game}</h2>
      <ul className="games-scores" data-testid="scores">{shown.players.map(player => <li key={player.player_id} className={shown.turn === player.player_id ? 'turn' : ''}>
        <span>{player.nickname}{player.player_id === me.player_id ? ' (you)' : ''}{player.away ? ' · away' : ''}</span>
        {reactions[player.player_id] && <span className="games-reaction" aria-label="reaction">{reactions[player.player_id]}</span>}
        {shown.game !== 'FOUR_IN_A_ROW' && shown.status !== 'LOBBY' && <strong>{player.score}</strong>}
      </li>)}</ul>

      {shown.status === 'LOBBY' && <div className="games-row">
        {!shown.you.joined && <button type="button" className="games-button primary" data-testid="join" disabled={busy} onClick={() => void run(() => games.act(shown.match_id, 'join', shown.seq))}>Join</button>}
        {shown.you.joined && <button type="button" className="games-button primary" data-testid="start" disabled={busy || shown.players.length < shown.limits.min} onClick={() => void run(() => games.act(shown.match_id, 'start', shown.seq))}>Start</button>}
        {shown.you.joined && <button type="button" className="games-button" disabled={busy} onClick={() => void run(() => games.act(shown.match_id, 'leave', shown.seq))}>Leave</button>}
      </div>}

      {shown.status === 'PLAYING' && <>
        {shown.game === 'QUICK_QUIZ'
          ? <QuickQuiz view={shown} seconds={seconds} busy={busy} onAnswer={(answer, round) =>
            void run(() => games.move(shown.match_id, shown.seq, { answer, round }))} />
          : <>
            <p className="games-turn" aria-live="polite" data-testid="turn"><strong>{turnName}</strong>{seconds != null && <span className="games-timer"> · {seconds}s</span>}</p>
            {shown.game === 'PAIRS'
              ? <Pairs view={shown} busy={busy || !shown.you.joined} onFlip={cell => void run(() => games.move(shown.match_id, shown.seq, { flip: cell }))} />
              : <FourInARow view={shown} busy={busy || !shown.you.joined} onDrop={column => void run(() => games.move(shown.match_id, shown.seq, { drop: column }))} />}
          </>}
        {shown.you.joined && <div className="games-row reactions" aria-label="Reactions">
          {REACTIONS.map(reaction => <button type="button" key={reaction.code} className="games-button reaction" aria-label={reaction.label} onClick={() => { games.react(shown.match_id, reaction.code).catch(() => {}) }}>{reaction.picture}</button>)}
        </div>}
        {shown.you.joined && shown.pauses_left > 0 && <button type="button" className="games-button" disabled={busy}
          onClick={() => void run(() => games.act(shown.match_id, 'pause', shown.seq))}>Pause game</button>}
        {shown.you.joined ? <button type="button" className="games-button" data-testid="leave" disabled={busy} onClick={() => void run(() => games.act(shown.match_id, 'leave', shown.seq))}>Leave game</button>
          : <p className="games-fineprint">You are watching this game.</p>}
      </>}

      {shown.status === 'PAUSED' && <div className="games-row">
        <p role="status">Game paused{seconds != null ? ` · ${seconds}s` : ''}</p>
        {shown.you.joined && <>
          <button type="button" className="games-button primary" disabled={busy}
            onClick={() => void run(() => games.act(shown.match_id, 'resume', shown.seq))}>Resume game</button>
          <button type="button" className="games-button" disabled={busy}
            onClick={() => void run(() => games.act(shown.match_id, 'leave', shown.seq))}>Leave game</button>
        </>}
      </div>}

      {shown.status === 'ENDED' && shown.game === 'FOUR_IN_A_ROW' && shown.grid &&
        <FourInARow view={shown} busy onDrop={() => {}} />}
      {shown.status === 'ENDED' && <div className="games-result" role="status" data-testid="result">
        {['FINISHED', 'FORFEIT'].includes(shown.result?.reason || '') && shown.result
          ? <p><strong>{shown.game === 'PAIRS' && shown.players.length === 1 ? `Done in ${shown.result.turns} turns!` : shown.game === 'QUICK_QUIZ' && shown.players.length === 1 ? `You scored ${shown.players[0].score} points!` : winners.length === 0 ? 'Draw' : winners.length > 1 ? `${winners.map(id => names[id] || 'Someone').join(' and ')} share the win!` : `${winners[0] === me.player_id ? 'You win' : `${names[winners[0]] || 'Someone'} wins`}!`}</strong></p>
          : <p>{ENDINGS[shown.result?.reason || ''] || 'The game has ended.'}</p>}
        <div className="games-row">
          <button type="button" className="games-button primary" data-testid="play-again" disabled={busy} onClick={() => void run(() => games.create(shown.game, shown.match_id))}>Play again</button>
          <button type="button" className="games-button" onClick={() => setDismissed(shown.match_id)}>Done</button>
        </div>
      </div>}
      {notice && <p className="games-error" role="alert" data-testid="games-notice">{notice}</p>}
    </div>}
  </section>
}
