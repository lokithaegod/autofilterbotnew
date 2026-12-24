import asyncio
import subprocess
import shutil
import os
import time
import ffmpeg
from pathlib import Path
from pyrogram.types import CallbackQuery
from config import Config
from pyrogram.types import Message
from __init__ import LOGGER
from helpers.utils import get_path_size
from helpers.display_progress import stage_progress
from helpers.subtitle_preview import media_command, media_duration
from helpers.mux_integrity import MuxIntegrityError, probe_media, validate_mux
from helpers.track_manager import TrackPlan


async def MergeVideo(input_file: str, user_id: int, message: Message, format_: str, duration=None):
    """
    This is for Merging Videos Together!
    :param `input_file`: input.txt file's location.
    :param `user_id`: Pass user_id as integer.
    :param `message`: Pass Editable Message for Showing FFmpeg Progress.
    :param `format_`: Pass File Extension.
    :return: This will return Merged Video File Path
    """
    output_vid = f"downloads/{str(user_id)}/[@yashoswalyo].{format_.lower()}"
    file_generator_command = [
        "ffmpeg",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        input_file,
        "-map",
        "0",
        "-c",
        "copy",
        output_vid,
    ]
    try:
        await media_command(
            *file_generator_command, timeout=900, duration=duration,
            progress=stage_progress(message, "Joining the videos…"),
        )
    except (ValueError, OSError, TimeoutError):
        return None
    return output_vid if os.path.isfile(output_vid) else None


async def MergeSub(filePath: str, subPath: str, user_id):
    """
    This is for Merging Video + Subtitle Together.

    Parameters:
    - `filePath`: Path to Video file.
    - `subPath`: Path to subtitile file.
    - `user_id`: To get parent directory.

    returns: Merged Video File Path
    """
    output = await MergeSubNew(filePath, subPath, user_id, [filePath, subPath])
    if output is None:
        raise ValueError("Could not mux subtitles into the video.")
    return shutil.move(output, filePath)


async def MergeSubNew(filePath: str, subPath: str, user_id, file_list, remove_tracks=(), status=None, *, output_path=None, live=None, track_preset=None):
    from helpers.subtitle_preview import SUBTITLE_TITLE

    command = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-y"]
    inputs = [arg for path in file_list for arg in ("-i", path)]
    muxcmd = ["-map", "0:v:0", "-map", "0:a?", "-c", "copy"]
    original = await probe_media(filePath)
    output = os.fspath(output_path) if output_path is not None else f"downloads/{user_id}/[@yashoswalyo]_softmuxed_video.mkv"
    plan = None
    expected_audio = None
    if track_preset is not None:
        uploads = [await probe_media(path) for path in file_list[1:]]
        plan = TrackPlan.build(original, uploads)
        if track_preset != "option_c":
            plan.apply(track_preset)
        muxcmd = plan.mux_args()
        streams = {item["index"]: item for item in original["streams"]}
        expected_audio = [streams[t.index] for t in plan.group("audio", True)]
        expected_subtitles = ["subrip" if t.codec == "mov_text" else t.codec
                              for t in plan.group("subtitle", True)]
    else:
        existing = [stream["index"] for stream in original["streams"] if stream["codec_type"] == "subtitle"]
        if not set(remove_tracks).issubset(existing):
            return None
        kept = [index for index in existing if index not in remove_tracks]
        expected_subtitles = []
        sub_track = 0
        for input_index, path in enumerate(file_list[1:], 1):
            for stream in (await probe_media(path))["streams"]:
                if stream["codec_type"] != "subtitle":
                    continue
                muxcmd += [
                    "-map", f"{input_index}:{stream['index']}",
                    f"-metadata:s:s:{sub_track}", f"title={SUBTITLE_TITLE}",
                    f"-metadata:s:s:{sub_track}", "language=mal",
                ]
                expected_subtitles.append(stream["codec_name"])
                sub_track += 1
        if not sub_track:
            return None
        codecs = {s["index"]: s["codec_name"] for s in original["streams"] if s["codec_type"] == "subtitle"}
        for index in kept:
            expected_subtitles.append(codecs[index])
            muxcmd += ["-map", f"0:{index}"]
        for index, codec in enumerate(expected_subtitles):
            if codec == "mov_text":
                muxcmd += [f"-c:s:{index}", "srt"]
                expected_subtitles[index] = "subrip"
        muxcmd += ["-disposition:s:0", "+default-forced"]
        for index in range(1, sub_track + len(kept)):
            muxcmd += [f"-disposition:s:{index}", "-default"]
    muxcmd.append(output)
    duration = await media_duration(filePath)
    for attempt in range(2):
        verified = False
        try:
            source_args = inputs if not attempt else [
                arg for path in file_list for arg in ("-fflags", "+genpts", "-i", path)
            ]
            label = "Retrying mux" if attempt else "Muxing subtitle tracks"
            progress = stage_progress(status, label + "…") if status else None
            if live:
                progress = live.stage(label, video_time=True)
            await media_command(
                *command, *source_args, *muxcmd, timeout=900, duration=duration,
                progress=progress,
            )
            if live:
                live.stage("Checking video, audio and subtitles")
            finished = await validate_mux(filePath, output, original, expected_subtitles=expected_subtitles,
                                          expected_audio=expected_audio)
            if plan:
                plan.verify(finished)
            verified = True
            return output
        except (ValueError, OSError, TimeoutError) as exc:
            LOGGER.warning("Mux attempt %s failed validation or processing: %s", attempt + 1, exc)
            if attempt:
                raise MuxIntegrityError(f"Mux validation failed: {exc}") from exc
        finally:
            if not verified:
                Path(output).unlink(missing_ok=True)



async def MergeAudio(videoPath: str, files_list: list, user_id, status=None):
    LOGGER.info("Generating Mux Command")
    muxcmd = []
    muxcmd.append("ffmpeg")
    muxcmd.append("-hide_banner")
    videoData = ffmpeg.probe(filename=videoPath)
    videoStreamsData = videoData.get("streams")
    audioTracks = 0
    for i in files_list:
        muxcmd.append("-i")
        muxcmd.append(i)
    muxcmd.append("-map")
    muxcmd.append("0:v:0")
    muxcmd.append("-map")
    muxcmd.append("0:a:?")
    audioTracks = 0
    for i in range(len(videoStreamsData)):
        if videoStreamsData[i]["codec_type"] == "audio":
            muxcmd.append(f"-disposition:a:{audioTracks}")
            muxcmd.append("0")
            audioTracks += 1
    fAudio = audioTracks
    for j in range(1, len(files_list)):
        muxcmd.append("-map")
        muxcmd.append(f"{j}:a")
        muxcmd.append(f"-metadata:s:a:{audioTracks}")
        muxcmd.append(f"title=Track {audioTracks+1} - tg@yashoswalyo")
        audioTracks += 1
    muxcmd.append(f"-disposition:s:a:{fAudio}")
    muxcmd.append("default")
    muxcmd.append("-map")
    muxcmd.append("0:s:?")
    muxcmd.append("-c:v")
    muxcmd.append("copy")
    muxcmd.append("-c:a")
    muxcmd.append("copy")
    muxcmd.append("-c:s")
    muxcmd.append("copy")
    muxcmd.append(f"downloads/{str(user_id)}/[@yashoswalyo]_export.mkv")

    LOGGER.info(muxcmd)
    try:
        await media_command(
            *muxcmd, timeout=900, duration=await media_duration(videoPath),
            progress=stage_progress(status, "Muxing audio tracks…") if status else None,
        )
    except (ValueError, OSError, TimeoutError):
        return None
    return muxcmd[-1]


async def cult_small_video(video_file, output_directory, start_time, end_time, format_):
    # https://stackoverflow.com/a/13891070/4723940
    out_put_file_name = (
        output_directory + str(round(time.time())) + "." + format_.lower()
    )
    file_generator_command = [
        "ffmpeg",
        "-ss",
        str(start_time),
        "-to",
        str(end_time),
        "-i",
        video_file,
        "-async",
        "1",
        "-strict",
        "-2",
        out_put_file_name,
    ]
    process = await asyncio.create_subprocess_exec(
        *file_generator_command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    e_response = stderr.decode().strip()
    t_response = stdout.decode().strip()
    LOGGER.info(e_response)
    LOGGER.info(t_response)
    if os.path.lexists(out_put_file_name):
        return out_put_file_name
    else:
        return None


async def take_screen_shot(video_file, output_directory, ttl):
    """
    This functions generates custom_thumbnail / Screenshot.

    Parameters:

    - `video_file`: Path to video file.
    - `output_directory`: Path where to save thumbnail
    - `ttl`: Timestamp to generate ss

    returns: This will return path of screenshot
    """
    # https://stackoverflow.com/a/13891070/4723940
    out_put_file_name = os.path.join(output_directory, str(time.time()) + ".jpg")
    if video_file.upper().endswith(
        (
            "MKV",
            "MP4",
            "WEBM",
            "AVI",
            "MOV",
            "OGG",
            "WMV",
            "M4V",
            "TS",
            "MPG",
            "MTS",
            "M2TS",
            "3GP",
        )
    ):
        file_genertor_command = [
            "ffmpeg",
            "-ss",
            str(ttl),
            "-i",
            video_file,
            "-vframes",
            "1",
            out_put_file_name,
        ]
        # width = "90"
        process = await asyncio.create_subprocess_exec(
            *file_genertor_command,
            # stdout must a pipe to be accessible as process.stdout
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        # Wait for the subprocess to finish
        stdout, stderr = await process.communicate()
        e_response = stderr.decode().strip()
        t_response = stdout.decode().strip()
    #
    if os.path.exists(out_put_file_name):
        return out_put_file_name
    else:
        return None


async def extractAudios(path_to_file, user_id):
    """
    docs
    """
    dir_name = os.path.dirname(os.path.dirname(path_to_file))
    if not os.path.exists(path_to_file):
        return None
    if not os.path.exists(dir_name + "/extract"):
        os.makedirs(dir_name + "/extract")
    videoStreamsData = ffmpeg.probe(path_to_file)
    # with open("data.json",'w') as f:
    #     f.write(json.dumps(videoStreamsData))
    extract_dir = dir_name + "/extract"
    audios = []
    for stream in videoStreamsData.get("streams"):
        try:
            if stream["codec_type"] == "audio":
                audios.append(stream)
        except Exception as e:
            LOGGER.warning(e)
    for audio in audios:
        extractcmd = []
        extractcmd.append("ffmpeg")
        extractcmd.append("-hide_banner")
        extractcmd.append("-i")
        extractcmd.append(path_to_file)
        extractcmd.append("-map")
        try:
            index = audio["index"]
            extractcmd.append(f"0:{index}")
            try:
                output_file: str = (
                    "("
                    + audio["tags"]["language"]
                    + ") "
                    + audio["tags"]["title"]
                    + "."
                    + audio["codec_type"]
                    + ".mka"
                )
                output_file = output_file.replace(" ", ".")
            except:
                output_file = str(audio["index"]) + "." + audio["codec_type"] + ".mka"
            extractcmd.append("-c")
            extractcmd.append("copy")
            extractcmd.append(f"{extract_dir}/{output_file}")
            LOGGER.info(extractcmd)
            subprocess.call(extractcmd)
        except Exception as e:
            LOGGER.error(f"Something went wrong: {e}")
    if get_path_size(extract_dir) > 0:
        return extract_dir
    else:
        LOGGER.warning(f"{extract_dir} is empty")
        return None


async def extractSubtitles(path_to_file, user_id):
    """
    docs
    """
    dir_name = os.path.dirname(os.path.dirname(path_to_file))
    if not os.path.exists(path_to_file):
        return None
    if not os.path.exists(dir_name + "/extract"):
        os.makedirs(dir_name + "/extract")
    videoStreamsData = ffmpeg.probe(path_to_file)
    # with open("data.json",'w') as f:
    #     f.write(json.dumps(videoStreamsData))
    extract_dir = dir_name + "/extract"
    subtitles = []
    for stream in videoStreamsData.get("streams"):
        try:
            if stream["codec_type"] == "subtitle":
                subtitles.append(stream)
        except Exception as e:
            LOGGER.warning(e)
    for subtitle in subtitles:
        extractcmd = []
        extractcmd.append("ffmpeg")
        extractcmd.append("-hide_banner")
        extractcmd.append("-i")
        extractcmd.append(path_to_file)
        extractcmd.append("-map")
        try:
            index = subtitle["index"]
            extractcmd.append(f"0:{index}")
            try:
                output_file: str = (
                    "("
                    + subtitle["tags"]["language"]
                    + ") "
                    + subtitle["tags"]["title"]
                    + "."
                    + subtitle["codec_type"]
                    + ".mka"
                )
                output_file = output_file.replace(" ", ".")
            except:
                try:
                    output_file = (
                        str(subtitle["index"])
                        + "."
                        + subtitle["tags"]["language"]
                        + "."
                        + subtitle["codec_type"]
                        + ".mka"
                    )
                except:
                    output_file = (
                        str(subtitle["index"]) + "." + subtitle["codec_type"] + ".mka"
                    )
            extractcmd.append("-c")
            extractcmd.append("copy")
            extractcmd.append(f"{extract_dir}/{output_file}")
            LOGGER.info(extractcmd)
            subprocess.call(extractcmd)
        except Exception as e:
            LOGGER.error(f"Something went wrong: {e}")
    if get_path_size(extract_dir) > 0:
        return extract_dir
    else:
        LOGGER.warning(f"{extract_dir} is empty")
        return None
