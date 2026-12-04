import asyncio

import numpy as np
import pytest
from numpy.typing import NDArray

from services.audio.source import SAMPLE_RATE
from services.transcription.engine import AsrSegment, AsrWord
from services.transcription.live import LiveQueue, to_live_segment
from services.transcription.segmenter import (
    LiveSegmenter,
    Pause,
    SegmenterConfig,
    SegmenterOutput,
    Utterance,
)
from services.vad.silero import WINDOW
from tests.fakes import LoudnessVad

Pcm = NDArray[np.int16]


def speech(seconds: float, level: int = 10_000) -> Pcm:
    return np.full(int(seconds * SAMPLE_RATE), level, np.int16)


def silence(seconds: float) -> Pcm:
    return np.zeros(int(seconds * SAMPLE_RATE), np.int16)


def run(
    *parts: Pcm, chunk: int = 1600, flush: bool = True, config: SegmenterConfig | None = None
) -> list[SegmenterOutput]:
    segmenter = LiveSegmenter(LoudnessVad(), config or SegmenterConfig())
    audio = np.concatenate(parts)
    outputs: list[SegmenterOutput] = []
    for start in range(0, len(audio), chunk):
        outputs += segmenter.feed(audio[start : start + chunk])
    return outputs + segmenter.flush() if flush else outputs


def finals(outputs: list[SegmenterOutput]) -> list[Utterance]:
    return [item for item in outputs if isinstance(item, Utterance) and item.final]


def partials(outputs: list[SegmenterOutput]) -> list[Utterance]:
    return [item for item in outputs if isinstance(item, Utterance) and not item.final]


def pauses(outputs: list[SegmenterOutput]) -> list[Pause]:
    return [item for item in outputs if isinstance(item, Pause)]


def seconds(samples: int) -> float:
    return samples / SAMPLE_RATE


class TestSegmenter:
    def test_splits_at_pauses_and_preserves_them(self) -> None:
        outputs = run(silence(1), speech(2), silence(3), speech(1), silence(1))
        assert [u.seq for u in finals(outputs)] == [0, 1]
        first, second = finals(outputs)
        assert seconds(first.start) == pytest.approx(0.5, abs=0.05)
        assert seconds(first.end) == pytest.approx(3.2, abs=0.05)
        assert seconds(second.start) == pytest.approx(5.5, abs=0.05)
        spans = [(round(seconds(p.start), 1), round(seconds(p.end), 1)) for p in pauses(outputs)]
        assert spans == [(0.0, 1.0), (3.0, 6.0), (7.0, 8.0)]

    def test_lead_in_never_overlaps_the_previous_utterance(self) -> None:
        first, second = finals(run(speech(1), silence(0.7), speech(1), silence(1)))
        assert first.end <= second.start

    def test_short_hesitation_does_not_split(self) -> None:
        assert len(finals(run(speech(1), silence(0.4), speech(1), silence(1)))) == 1

    def test_utterance_audio_is_the_original_samples(self) -> None:
        audio = np.concatenate([silence(1), speech(2) + np.arange(32000, dtype=np.int16) % 100])
        audio = np.concatenate([audio, silence(1)])
        for utterance in (u for u in run(audio) if isinstance(u, Utterance)):
            start = utterance.audio_start
            assert np.array_equal(utterance.pcm, audio[start : start + len(utterance.pcm)])
            assert len(utterance.pcm) == utterance.end - start

    @pytest.mark.parametrize("chunk", [1, 160, 512, 1600, 7777, 100_000])
    def test_result_does_not_depend_on_chunk_size(self, chunk: int) -> None:
        parts = [silence(0.5), speech(1.3), silence(0.9), speech(0.7), silence(0.8)]
        if chunk == 1:
            parts = [silence(0.2), speech(0.3), silence(0.7)]

        def spans(size: int) -> list[tuple[int, int]]:
            return [(u.start, u.end) for u in finals(run(*parts, chunk=size))]

        assert spans(chunk) == spans(512)

    def test_partials_grow_and_share_the_final_sequence(self) -> None:
        outputs = run(speech(3.5), silence(1))
        growing = partials(outputs)
        assert len(growing) == 3
        assert {u.seq for u in growing} == {0}
        assert [u.end for u in growing] == sorted({u.end for u in growing})
        assert all(u.start == finals(outputs)[0].start for u in growing)

    def test_speech_at_the_end_is_not_lost(self) -> None:
        (last,) = finals(run(silence(1), speech(1.01)))
        assert last.end == len(silence(1)) + len(speech(1.01))

    def test_click_is_ignored_but_stays_inside_the_pause(self) -> None:
        outputs = run(silence(1), speech(0.05), silence(2))
        assert finals(outputs) == []
        assert max(seconds(p.end) for p in pauses(outputs)) == pytest.approx(3, abs=0.05)
        assert sum(seconds(p.end - p.start) for p in pauses(outputs)) >= 2.9

    def test_silence_uses_bounded_memory(self) -> None:
        segmenter = LiveSegmenter(LoudnessVad(), SegmenterConfig())
        for _ in range(600):
            segmenter.feed(silence(0.1))
        assert len(segmenter._buffer) < SAMPLE_RATE

    def test_endless_speech_is_cut_with_contiguous_ranges_and_overlapping_audio(self) -> None:
        outputs = run(speech(50), silence(1))
        cuts = finals(outputs)
        assert len(cuts) >= 3
        assert all(seconds(len(u.pcm)) <= 17 for u in cuts)
        for before, after in zip(cuts, cuts[1:], strict=False):
            assert before.end == after.start == before.keep_until == after.keep_from
            assert after.audio_start == after.start - SAMPLE_RATE
            assert before.audio_start + len(before.pcm) == before.end + SAMPLE_RATE
        assert (cuts[0].keep_from, cuts[-1].keep_until) == (None, None)

    def test_cut_prefers_the_quietest_moment(self) -> None:
        dip = speech(WINDOW * 4 / SAMPLE_RATE, level=4500)
        first = finals(run(speech(12), dip, speech(10), silence(1)))[0]
        assert seconds(first.end) == pytest.approx(12.06, abs=0.1)

    def test_cut_in_silence_is_clean(self) -> None:
        gap = silence(0.3)
        first, second = finals(run(speech(12), gap, speech(10), silence(1)))
        assert 12 < seconds(first.end) < 12.3
        assert first.end == second.start == second.audio_start
        assert (first.keep_until, second.keep_from) == (None, None)
        assert first.audio_start + len(first.pcm) == first.end

    def test_soft_tail_after_an_overlapping_cut_is_kept(self) -> None:
        config = SegmenterConfig(max_utterance_ms=5000)
        outputs = finals(run(speech(4), speech(1.5, level=2000), silence(1), config=config))
        assert outputs[0].keep_until is not None
        assert seconds(outputs[-1].end) >= 5.5

    def test_silent_tail_after_a_clean_cut_is_not_transcribed(self) -> None:
        config = SegmenterConfig(max_utterance_ms=5000, min_silence_ms=3000)
        outputs = run(speech(3.5), silence(4), config=config)
        assert len(finals(outputs)) == 1

    def test_jump_closes_speech_and_does_not_call_missing_audio_a_pause(self) -> None:
        segmenter = LiveSegmenter(LoudnessVad(), SegmenterConfig())
        outputs = segmenter.feed(speech(1))
        outputs += segmenter.jump_to(10 * SAMPLE_RATE)
        outputs += segmenter.feed(speech(1))
        outputs += segmenter.flush()
        before, after = finals(outputs)
        assert before.end <= SAMPLE_RATE
        assert after.start == 10 * SAMPLE_RATE
        assert pauses(outputs) == []

    def test_resumes_at_position_and_sequence(self) -> None:
        segmenter = LiveSegmenter(LoudnessVad(), SegmenterConfig(), start=48_000, first_seq=9)
        (utterance,) = finals(segmenter.feed(speech(1)) + segmenter.flush())
        assert (utterance.seq, utterance.start) == (9, 48_000)

    def test_flush_without_audio(self) -> None:
        assert LiveSegmenter(LoudnessVad(), SegmenterConfig()).flush() == []


def utterance(**values: object) -> Utterance:
    defaults: dict[str, object] = {
        "seq": 3,
        "start": 32_000,
        "end": 64_000,
        "audio_start": 32_000,
        "pcm": np.zeros(1, np.int16),
        "final": True,
    }
    return Utterance(**{**defaults, **values})  # type: ignore[arg-type]


def word(text: str, start: float, end: float) -> AsrWord:
    return AsrWord(text, start, end, 0.9)


class TestToLiveSegment:
    def test_places_words_on_the_recording_timeline(self) -> None:
        result = AsrSegment(
            " Hello there.",
            0,
            1,
            -0.2,
            0.1,
            "en",
            [word(" Hello", 0, 0.4), word(" there.", 0.5, 1)],
        )
        segment = to_live_segment(utterance(), [result])
        assert (segment.seq, segment.text, segment.language) == (3, "Hello there.", "en")
        assert (segment.start_ms, segment.end_ms) == (2000, 4000)
        assert [(w.text, w.start_ms, w.end_ms) for w in segment.words] == [
            ("Hello", 2000, 2400),
            ("there.", 2500, 3000),
        ]

    def test_boundary_word_is_kept_by_exactly_one_side(self) -> None:
        cut = 10 * SAMPLE_RATE
        words = [word(" one", 8.0, 8.5), word(" two", 9.7, 10.2), word(" three", 9.9, 10.4)]
        before = utterance(start=0, audio_start=0, keep_until=cut)
        after = utterance(start=cut, audio_start=cut - SAMPLE_RATE, keep_from=cut)
        shifted = [word(w.text, w.start - 9, w.end - 9) for w in words]
        left = to_live_segment(before, [AsrSegment("", 0, 11, words=words)])
        right = to_live_segment(after, [AsrSegment("", 0, 2, words=shifted)])
        assert (left.text, right.text) == ("one two", "three")

    @pytest.mark.parametrize(
        ("left", "right"),
        [
            # Both sides place "and" on their own side of the cut: it must not be repeated.
            (
                [(" stable", 9.2, 9.6), (" and", 9.7, 10.0)],
                [(" And", 10.0, 10.3), (" the", 10.3, 10.6)],
            ),
            # Both sides place "and" on the other side: it must not be lost.
            (
                [(" stable", 9.2, 9.6), (" and", 9.9, 10.3)],
                [(" and,", 9.6, 9.9), (" the", 10.3, 10.6)],
            ),
        ],
    )
    def test_word_time_jitter_at_a_cut(
        self, left: list[tuple[str, float, float]], right: list[tuple[str, float, float]]
    ) -> None:
        cut = 10 * SAMPLE_RATE
        before = utterance(start=0, audio_start=0, keep_until=cut)
        after = utterance(start=cut, audio_start=cut - SAMPLE_RATE, keep_from=cut)
        left_result = [AsrSegment("", 0, 11, words=[word(*w) for w in left])]
        right_words = [word(t, start - 9, end - 9) for t, start, end in right]
        first = to_live_segment(before, left_result)
        second = to_live_segment(
            after, [AsrSegment("", 0, 2, words=right_words)], (before, left_result)
        )
        spoken = f"{first.text} {second.text}".lower().replace(",", "")
        assert spoken == "stable and the"

    def test_genuinely_repeated_word_at_a_cut_is_kept(self) -> None:
        cut = 10 * SAMPLE_RATE
        before = utterance(start=0, audio_start=0, keep_until=cut)
        after = utterance(start=cut, audio_start=cut - SAMPLE_RATE, keep_from=cut)
        left = [AsrSegment("", 0, 11, words=[word(" no", 9.0, 9.2)])]
        right = [AsrSegment("", 0, 2, words=[word(" no", 1.1, 1.3)])]
        assert to_live_segment(after, right, (before, left)).text == "no"

    def test_different_hindi_words_at_a_cut_are_both_kept(self) -> None:
        cut = 10 * SAMPLE_RATE
        before = utterance(start=0, audio_start=0, keep_until=cut)
        after = utterance(start=cut, audio_start=cut - SAMPLE_RATE, keep_from=cut)
        left = [AsrSegment("", 0, 11, words=[word(" की", 9.7, 10.0)])]
        right = [AsrSegment("", 0, 2, words=[word(" का", 1.0, 1.3)])]
        assert to_live_segment(after, right, (before, left)).text == "का"

    def test_text_without_word_times_is_kept(self) -> None:
        assert to_live_segment(utterance(), [AsrSegment(" hi", 0, 1)]).text == "hi"

    def test_no_recognized_speech(self) -> None:
        segment = to_live_segment(utterance(), [])
        assert (segment.text, segment.words, segment.avg_logprob) == ("", [], None)

    def test_joins_several_results(self) -> None:
        results = [AsrSegment(" a", 0, 1, -0.2), AsrSegment(" b", 1, 2, -0.4)]
        segment = to_live_segment(utterance(), results)
        assert segment.text == "a b"
        assert segment.avg_logprob == pytest.approx(-0.3)


class TestLiveQueue:
    async def test_keeps_every_final_and_only_the_newest_partial(self) -> None:
        queue: LiveQueue[Pause] = LiveQueue()
        queue.put(utterance(seq=0, final=False))
        queue.put(utterance(seq=0))
        queue.put(Pause(0, 1))
        queue.put(utterance(seq=1))
        queue.put(utterance(seq=2, final=False, end=1))
        queue.put(utterance(seq=2, final=False, end=2))
        taken = [await queue.get() for _ in range(4)]
        assert [(getattr(i, "seq", "pause"), getattr(i, "final", None)) for i in taken] == [
            (0, True),
            ("pause", None),
            (1, True),
            (2, False),
        ]
        assert isinstance(taken[3], Utterance) and taken[3].end == 2

    async def test_close_drains_finals_then_ends(self) -> None:
        queue: LiveQueue[Pause] = LiveQueue()
        queue.put(utterance(seq=0))
        queue.put(utterance(seq=1, final=False))
        queue.close()
        first = await queue.get()
        assert isinstance(first, Utterance) and first.final
        assert await queue.get() is None

    async def test_waits_for_work(self) -> None:
        queue: LiveQueue[Pause] = LiveQueue()
        waiting = asyncio.create_task(queue.get())
        await asyncio.sleep(0)
        assert not waiting.done()
        queue.put(Pause(0, 1))
        assert await waiting == Pause(0, 1)

    async def test_reports_lag(self) -> None:
        queue: LiveQueue[Pause] = LiveQueue()
        queue.put(utterance(pcm=np.zeros(SAMPLE_RATE * 2, np.int16)))
        queue.put(Pause(0, 1))
        assert queue.lag_ms == 2000
