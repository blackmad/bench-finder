import { useState } from "react"
import { Link } from "react-router-dom"
import { headline } from "../data/describe"
import { useBenchIndex } from "../data/hooks"
import { type FeedItem, useFeed } from "../data/social"
import type { BenchFeature } from "../data/types"
import { timeAgo } from "../lib/timeAgo"

/** Recent notes, ratings and public favourites, across the whole map. */
export function Feed({ onOpen }: { onOpen: (id: number) => void }) {
  const { data } = useFeed()
  // Any bench, not just the photographed place leaders on the map.
  const byId = useBenchIndex()
  // Benches the current data no longer has (hidden since) are left out.
  const [more, setMore] = useState(false)
  // Folded on phones, where the rail sits under the map; open on wider screens.
  const [open, setOpen] = useState(
    () =>
      typeof window === "undefined" ||
      !window.matchMedia?.("(max-width: 760px)").matches
  )
  const all = (data?.items ?? []).filter((i) => byId.has(i.benchId))
  const items = all.slice(0, more ? 12 : 4)
  if (!items.length) return null
  return (
    <section className="feed" aria-labelledby="h-feed">
      <h2 id="h-feed" className="caps">
        <button
          type="button"
          className="feedtoggle"
          aria-expanded={open}
          aria-controls="feed-list"
          onClick={() => setOpen((o) => !o)}
        >
          Lately on Bench Finder
          {open ? null : (
            <span className="feedlast"> · {timeAgo(items[0].at)}</span>
          )}
          <svg
            viewBox="0 0 12 12"
            width="10"
            height="10"
            aria-hidden="true"
            className="feedchev"
          >
            <path
              d="M2 4l4 4 4-4"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.6"
            />
          </svg>
        </button>
      </h2>
      {open ? (
        <>
          <ul id="feed-list">
            {items.map((i) => (
              <li key={i.key}>
                <FeedLine
                  item={i}
                  name={headline(
                    (byId.get(i.benchId) as BenchFeature).properties
                  )}
                  onOpen={onOpen}
                />
                <time dateTime={i.at}>{timeAgo(i.at)}</time>
              </li>
            ))}
          </ul>
          {all.length > 4 ? (
            <button
              type="button"
              className="linkbtn feedmore"
              aria-expanded={more}
              onClick={() => setMore((m) => !m)}
            >
              {more ? "Less" : "More"}
            </button>
          ) : null}
        </>
      ) : null}
    </section>
  )
}

function FeedLine({
  item: i,
  name,
  onOpen,
}: {
  item: FeedItem
  name: string
  onOpen: (id: number) => void
}) {
  const bench = (
    <button type="button" className="linkbtn" onClick={() => onOpen(i.benchId)}>
      {name}
    </button>
  )
  if (i.kind === "note") {
    return (
      <p>
        <b>{i.who}</b>{" "}
        {i.rating ? (
          <>
            <span role="img" aria-label={`${i.rating} of 5 stars`}>
              {"★".repeat(i.rating)}
            </span>{" "}
          </>
        ) : null}
        on {bench}: <q>{i.text}</q>
      </p>
    )
  }
  if (i.kind === "rating") {
    return (
      <p>
        {i.who ? (
          <>
            <b>{i.who}</b> gave {bench}{" "}
          </>
        ) : (
          <>{bench} got </>
        )}
        <span role="img" aria-label={`${i.rating} of 5 stars`}>
          {"★".repeat(i.rating)}
        </span>
      </p>
    )
  }
  return (
    <p>
      <Link to={`/u/${i.page}`}>
        <b>{i.who}</b>
      </Link>{" "}
      added {bench} to their favourites
    </p>
  )
}
