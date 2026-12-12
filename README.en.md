# AIVID
[🇰🇷 한국어](README.md) | **🌎 English**

Gachon Univ P-Practical Project (60000_103) SW(02) Team 1

AIVID is a video editing assistant. Describe the edit you want in natural language, and the AI builds an edit plan. After you review the plan, it produces a video with cuts and subtitles applied.

> The app's interface is in Korean. UI labels are given in English with the original Korean label in parentheses.

## Features

- **Natural-language edit requests**: delete or keep sections, reorder them, or extract only the parts that cover a given topic or keyword
- **Subtitles**: generate subtitles from speech recognition results, edit the text, emphasize it (color, weight, size), and set position and style
- **Edit plan review**: before the video is rendered, check the sections to keep in a table, and keep sending requests to revise the plan
- **Merging multiple videos**: attach several videos and edit them in one go
- **Export**: download the edited mp4 and the subtitle files (ass, srt)
- **Saving and loading projects**: save the chat, videos, transcript, and last plan, and pick up where you left off
- **Local first**: speech recognition runs on your own computer, and the LLM can be any OpenAI-compatible API, either in the cloud or on a local server (llama.cpp, etc.)

## How It Works

```mermaid
flowchart LR
    A[Video + edit request] --> B[Local speech recognition<br/>faster-whisper]
    B --> C[LLM edit plan generation<br/>llm_planner]
    C --> D[Plan validation]
    D --> E[Plan review<br/>UI]
    E --> F[ASS subtitle generation]
    F --> G[FFmpeg rendering<br/>video_editor]
    G --> H[mp4 / ass / srt]
```

The LLM receives only the **speech recognition result (text) and the request sentence**, not the video file. The LLM's response is used only after its format and time ranges have been validated. If validation fails, the app explains the cause and asks again.

With this structure, the goal is to minimize privacy exposure and cost even when using an API model, and to balance performance, speed, and privacy when using a local LLM.

## Requirements

- Python 3.11 to 3.14 (3.15 and later are not yet supported by the speech recognition library. The easy launcher tries to install a matching version if none is found.)
- FFmpeg (a build that includes the subtitle filter (libass) and libx264, needed to burn subtitles into the video)
- Internet connection: needed on first run to download the Whisper model, and for API calls when using a cloud LLM
- An LLM server or API key (OpenAI-compatible API)

## How to Use

### 1. Main screen

<p align="center">
  <img src="images/01.png" alt="Initial screen" width="800">
</p>

This is the **Project Workspace** (프로젝트 작업실) that appears first when you launch the app. Attach a video with the **+** button in the input box at the bottom, then type an edit request to start editing. Clicking the **Cut Editing & Trimming** (컷 편집 및 트리밍) or **Auto Subtitle Generation** (자동 자막 생성) card in the middle fills the input box with an example request. The left sidebar lets you start a new chat, load a project, open Settings (LLM connection), and save a project.

### 2. Settings screen

<p align="center">
  <img src="images/02.png" alt="Settings screen" width="800">
</p>

Connect the AI model that creates edit plans from **Settings** (설정) in the sidebar. Any OpenAI-compatible API works, whether it is a cloud service or a local server (Ollama, llama-server, etc.).

- **API address** (API 주소): the address of the server to use. It usually ends with `/v1`.
- **Model name** (모델 이름): the model to use. For a local server, any value works.
- **API key** (API 키): can be left blank for a local server.
- **Response timeout** (응답 대기 시간): 300 seconds by default.

When you press **Save settings** (설정 저장), the values, including the API key, are saved to `~/AIVID_projects/config.json` **without encryption**. Do not use this on a shared computer.

### 3. Loading a project

<p align="center">
  <img src="images/03.png" alt="AIVID project loading screen" width="800">
</p>

Load a saved project to continue working on it. Saved projects are listed with their name, save time, number of requests, and video file name. Press **Load** (불러오기) to restore the chat history, videos, transcript, and last edit plan. Projects are saved in `~/AIVID_projects/`. To save one from the workspace, use **Save project** (프로젝트 저장) in the sidebar.

### 4. Reviewing the edit plan

<p align="center">
  <img src="images/04.png" alt="AIVID edit plan review screen" width="800">
</p>

When you enter an edit request, the AI creates an edit plan and shows it to you. The sections to keep appear as a table (number, start, end, length) with a total, so check it before the video is made. If it is not what you wanted, keep sending requests such as "remove the last section" and the plan will be revised. When you are satisfied, press **Make video with this plan** (이 계획으로 영상 만들기).

### 5. Result video and downloads

<p align="center">
  <img src="images/05.png" alt="AIVID result video screen" width="800">
</p>

Pressing **Make video with this plan** (이 계획으로 영상 만들기) creates the edited video. You can play it right on the screen, and the result length, processing time, and whether subtitles are included are shown alongside. Download the video with **Download mp4** (mp4 받기) and the subtitles with **Download ass** (ass 받기) and **Download srt** (srt 받기).

## Installation and Running

### Easy launcher (recommended)

After downloading the repository, double-click the launcher file.

- macOS: `AIVID.command` (you may need to right-click > Open the first time)
- Windows: `AIVID.bat`

The launcher handles the following automatically: creating `.venv` and installing packages (if no matching Python is found, it tries `brew` on macOS and `winget` on Windows), checking FFmpeg (if missing, it tries `brew` on macOS and `winget` on Windows, and shows instructions if neither tool is available), finding a free port, starting the server, and opening the app window. Closing the window or pressing `Ctrl+C` stops the server. You can also run it from a terminal with `python3 launcher.py`.

### Manual run

```sh
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python -m pip install -r requirements.txt
streamlit run ui.py
```

### FFmpeg

| OS | Install |
|---|---|
| macOS | `brew install ffmpeg-full` (the default `ffmpeg` has no subtitle filter) |
| Windows | `winget install --id Gyan.FFmpeg -e` |

To verify the installation, run `python -m video_editor check`. FFmpeg is looked up in this order: the `AIVID_FFMPEG` environment variable, `video_editor/bin/` or `bin/`, the ffmpeg-full install path, and `PATH`. Subtitles use the Pretendard font included in the repository (`assets/fonts/`).

## LLM Settings

Enter these in the app's **Settings** (설정) menu. The values are saved to `~/AIVID_projects/config.json`, and the **API key is stored in plain text**. Be careful on shared computers or when running from a shared drive.

| Item | Description |
|---|---|
| API address | Address of an OpenAI-compatible server (usually ends with `/v1`) |
| Model name | The model to use (any value for a local server) |
| API key | Can be left blank for a local server |
| Response timeout | 300 seconds by default |

### Tested models and recommended settings

We tested the models below with 10 Korean videos and 50 edit requests. The app works the same when you switch LLMs, and any server that supports an OpenAI-compatible API can be connected.

| Model | How it runs | Characteristics |
|---|---|---|
| **gemma4:e4b** (recommended for local) | Ollama | Light and fast. It handles most requests well, but sometimes sets the start or end of a section about one sentence too wide or too narrow. |
| gpt-oss:20b | Ollama | Rarely produces format errors and is stable. However, it uses a lot of GPU memory (a 16GB-class GPU is recommended), and for subtitle emphasis requests its responses could grow long enough to time out. |
| **Gemini 3.5 Flash-Lite** (recommended for cloud) | Gemini API | The most accurate and fastest at choosing sections. The free tier has a daily call limit, and the transcript text is sent to an external server. |

Models we tested but do not recommend:

- **qwen3.5 (4b, 9b)**: they think (thinking) at length before answering, so they are slow, and they often hit the length limit and fail before producing an answer.
- **gemma4:12b**: responses were cut off in some requests for the same reason.
- **gemma4:e2b**: it often produced format errors in which the sections to keep overlap each other.

**Setup tips**
- When using a local LLM, set the context length large enough (for example, 16K or more). If it is too short, a long transcript gets cut off.
- Reasoning models that think at length are slow and prone to cut-off responses, so we do not recommend them.
- The edit plan prompt is written in English so that even small models follow its instructions well (`llm_planner/prompts.py`).

## Project Structure

```
ui.py                  Streamlit UI (workspace, project loading, settings)
launcher.py            Easy launcher (called by AIVID.command and AIVID.bat)
stt.py                 Local speech recognition (faster-whisper)
llm_planner/           LLM integration, edit plan validation, ASS subtitle generation
video_editor/          FFmpeg-based cut editing and subtitle burn-in
assets/fonts/          Subtitle font (Pretendard) and its license
assets/logo/           Logos
tests/                 video_editor test files
```

## Known Limitations

- Speech recognition takes time in proportion to the video length. Long videos can take a long time.
- The app was built for Korean speech, and speech recognition accuracy can drop in noisy environments.
- Cuts can only be made at sentence boundaries obtained from speech recognition.
- Responses depend on the AI model and may contain mistakes. Always check the result.
- Unless you ask otherwise, typos in the speech recognition result tend to appear in the subtitles as they are.
- If you only state an order, such as "move A to the front," each model interprets differently whether to keep or drop the rest. To drop the rest, say so as well, for example "remove the rest."

## License

The code of this project is released under the [MIT License](LICENSE). Bundled third-party components such as fonts follow their own licenses below.
Our team holds rights only to the code we wrote. The rights to third-party components, external models, and services belong to their respective owners.

- This software is provided "as is" under the MIT License, and our team is not responsible for any damages arising from its use.
- Edit plans and subtitles are generated by an AI model and may be wrong. Be sure to check the results before using them.
- You are responsible for confirming rights such as copyright and portrait rights for the video and audio you edit, and for how you use the results.
- When you use a cloud LLM, the speech recognition result (transcript text) and the request sentence are sent to that service, and their handling follows each service's terms of service and privacy policy.

## Major Third-Party Licenses

The table below lists only the major components. It does not list the licenses of every third-party component, including indirect dependencies. Please check the latest license of each component yourself before use. The contents of the table are as of the time of writing, and their accuracy is not guaranteed.

| Component | License |
|---|---|
| Pretendard font (`assets/fonts/`) | SIL Open Font License 1.1 (`assets/fonts/OFL.txt`) |
| FFmpeg | LGPL/GPL (depends on the build. Not included in the repository.) |
| faster-whisper, Whisper model | MIT |
| Streamlit, openai Python SDK | Apache-2.0 |
| NumPy | BSD-3-Clause |

LLM models (Gemma, gpt-oss, Gemini, etc.) are not included in this repository and follow the licenses and terms of use of each model and service. Separately installed programs such as FFmpeg also follow the license of the build you installed.
