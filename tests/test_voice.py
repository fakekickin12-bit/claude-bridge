"""Offline voice input with a stand-in recognizer and synthetic audio. No microphone, network or model."""
import io
import os
import threading
import time
import wave
from array import array

import pytest

import voice
from core import BridgeError, load_config
from voice_fixture import fake_program, tone


def samples_of(data):
    with wave.open(io.BytesIO(data), "rb") as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (1, 2, voice.RATE)
        values = array("h")
        values.frombytes(audio.readframes(audio.getnframes()))
    return values


@pytest.mark.parametrize("rate,channels,sample_format", [
    (16000, 1, "s16"), (48000, 2, "s16"), (48000, 2, "f32"), (44100, 1, "s32"), (22050, 2, "u8"), (32000, 1, "f32")])
def test_microphone_formats_become_16k_mono_wav_of_the_same_length_and_level(rate, channels, sample_format):
    data = voice.pcm_to_wav(tone(1.0, rate, channels, sample_format), rate, channels, sample_format)
    values = samples_of(data)
    assert abs(len(values) - voice.RATE) <= 2
    assert 0.3 * 32767 < max(values) < 0.45 * 32767, "Loudness is preserved across conversions"
    assert abs(voice.check_wav(data) - 1.0) < 0.01


def test_unsupported_recording_layouts_are_rejected_clearly():
    for rate, channels, sample_format in [(16000, 1, "s24"), (4000, 1, "s16"), (16000, 0, "s16"), (16000, 9, "s16")]:
        with pytest.raises(BridgeError, match="录音格式"):
            voice.pcm_to_wav(b"\0" * 64, rate, channels, sample_format)


def test_only_real_bounded_speech_audio_is_accepted():
    good = voice.pcm_to_wav(tone(1.0), 16000, 1, "s16")
    assert voice.check_wav(good) == pytest.approx(1.0, abs=0.01)
    with pytest.raises(BridgeError, match="有效的 WAV"):
        voice.check_wav(b"not audio at all")
    with pytest.raises(BridgeError, match="太短"):
        voice.check_wav(voice.pcm_to_wav(tone(0.1), 16000, 1, "s16"))
    with pytest.raises(BridgeError, match="没有录到声音"):
        voice.check_wav(voice.pcm_to_wav(tone(1.0, amplitude=0.0), 16000, 1, "s16"))
    with pytest.raises(BridgeError, match="过长"):
        voice.check_wav(b"\0" * (voice.MAX_WAV_BYTES + 1))
    stereo = io.BytesIO()
    with wave.open(stereo, "wb") as audio:
        audio.setnchannels(2)
        audio.setsampwidth(2)
        audio.setframerate(voice.RATE)
        audio.writeframes(tone(1.0, channels=2))
    with pytest.raises(BridgeError, match="16 kHz"):
        voice.check_wav(stereo.getvalue())


def test_program_and_model_are_found_from_settings_or_the_drop_in_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    data = tmp_path / "data"
    assert not voice.configured({}, data)
    with pytest.raises(BridgeError, match="语音识别程序"):
        voice.require({}, data)
    folder = voice.voice_folder(data)
    folder.mkdir(parents=True)
    (folder / "whisper-cli.exe").write_bytes(b"placeholder")
    with pytest.raises(BridgeError, match="模型"):
        voice.require({}, data)
    (folder / "ggml-small.bin").write_bytes(b"placeholder")
    (folder / "ggml-base.bin").write_bytes(b"placeholder")
    binary, model, language = voice.require({"language": "unknown"}, data)
    assert binary == str(folder / "whisper-cli.exe") and model == str(folder / "ggml-base.bin") and language == "zh"
    assert voice.configured(None, data)
    chosen = tmp_path / "chosen.bin"
    chosen.write_bytes(b"placeholder")
    assert voice.resolve({"model": str(chosen), "language": "auto"}, data)[1:] == (str(chosen), "auto")
    assert not voice.configured({"binary": str(tmp_path / "missing.exe")}, data)
    assert load_config(tmp_path / "absent.json")["voice"] == {"binary": "", "model": "", "language": "zh"}


def test_transcription_runs_locally_and_leaves_no_recording_behind(tmp_path):
    data = tmp_path / "数据"   # A data folder with non-ASCII characters must still work.
    program, model, calls = fake_program(tmp_path / "program", " 请检查这个合成项目，\n然后运行测试。\n[BLANK_AUDIO]\n")
    settings = {"binary": program, "model": model, "language": "zh"}
    recording = voice.pcm_to_wav(tone(1.2), 16000, 1, "s16")
    assert voice.transcribe(recording, settings, data_dir=data) == "请检查这个合成项目，然后运行测试。"
    call = calls()[0]
    assert call["args"][:6] == ["-m", model, "-f", "audio.wav", "-l", "zh"]
    assert {"-nt", "-np", "-otxt"} <= set(call["args"]) and call["args"][call["args"].index("-of") + 1] == "text"
    assert os.path.dirname(call["cwd"]) == str(data / "voice-runs")
    assert list((data / "voice-runs").iterdir()) == [], "The recording and its text file are deleted afterwards"


@pytest.mark.parametrize("plan,message", [
    ({"exit": 3}, "语音识别未完成"), ({"write": False}, "语音识别未完成"), ({"text": " \n[BLANK_AUDIO]\n"}, "没有识别到语音")])
def test_recognizer_failures_are_reported_and_cleaned_up(tmp_path, plan, message):
    program, model, _ = fake_program(tmp_path / "program", **{"text": "unused", **plan})
    with pytest.raises(BridgeError, match=message):
        voice.transcribe(voice.pcm_to_wav(tone(1.0), 16000, 1, "s16"), {"binary": program, "model": model}, data_dir=tmp_path)
    assert list((tmp_path / "voice-runs").iterdir()) == []


def test_invalid_audio_never_starts_the_program_and_missing_program_is_explained(tmp_path):
    program, model, calls = fake_program(tmp_path / "program")
    with pytest.raises(BridgeError, match="有效的 WAV"):
        voice.transcribe(b"RIFFnot-a-recording", {"binary": program, "model": model}, data_dir=tmp_path)
    assert calls() == []
    with pytest.raises(BridgeError, match="语音识别程序"):
        voice.transcribe(voice.pcm_to_wav(tone(1.0), 16000, 1, "s16"), {"binary": str(tmp_path / "gone"), "model": model},
                         data_dir=tmp_path)


def test_cancel_stops_a_slow_recognition_promptly(tmp_path):
    program, model, _ = fake_program(tmp_path / "program", sleep=20)
    cancel = threading.Event()
    threading.Timer(.3, cancel.set).start()
    started = time.monotonic()
    with pytest.raises(BridgeError):
        voice.transcribe(voice.pcm_to_wav(tone(1.0), 16000, 1, "s16"), {"binary": program, "model": model},
                         data_dir=tmp_path, cancel=cancel)
    assert time.monotonic() - started < 10
    assert list((tmp_path / "voice-runs").iterdir()) == []


def test_text_cleanup_and_appending_keep_chinese_tight_and_latin_words_apart():
    assert voice.clean_text("你好，\n世界。\n") == "你好，世界。"
    assert voice.clean_text("Run the tests\nagain (now)\x07") == "Run the tests again (now)"
    assert voice.clean_text("[MUSIC]\n[BLANK_AUDIO]") == ""
    assert voice.append_text("", "新指令") == "新指令"
    assert voice.append_text("检查项目", "并运行测试") == "检查项目并运行测试"
    assert voice.append_text("run tests", "again") == "run tests again"
    assert voice.append_text("第一行\n", "第二行") == "第一行\n第二行"


def test_stale_voice_scratch_is_swept_but_a_running_one_is_kept(tmp_path):
    fixed = 1_768_464_000  # 2026-01-15T08:00:00Z
    old, new = tmp_path / "voice-runs" / "voice-old", tmp_path / "voice-runs" / "voice-new"
    for folder, age in ((old, 3 * 24 * 3600), (new, 60)):
        folder.mkdir(parents=True)
        (folder / "audio.wav").write_bytes(b"synthetic leftover")
        os.utime(folder, (fixed - age,) * 2)
    voice.sweep_scratch(tmp_path, fixed)
    assert not old.exists() and new.is_dir()
