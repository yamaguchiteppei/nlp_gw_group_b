# Slide Library（仮称）

PDF・PPTXをスライド単位で探し、過去資料の構成や表現を再利用するためのプラットフォーム。研究室での利用から始めるが、用途は研究発表に限定しない。

## 目的

人間が資料をファイル単位だけでなく**ページ単位で検索・閲覧**できるようにする。また、AIエージェントが同じスライド資産を検索し、過去資料を参考に実用的なスライドを作成するための検索基盤を構築する。まず人間向けのライブラリを実装し、エージェントによる検索と生成への連携を段階的に進める。

## 背景

過去のPPTXや、PPTXから変換してGoogle Driveに保管したPDFは、通常ファイル単位で管理されている。「研究背景を説明するページ」「モデル概要図」のようなページ単位の発見が難しい。Google Driveの「論文読み会」「言語処理学会」などのフォルダ階層も、検索・絞り込みに利用したい。

## 最初の目標

React/Vite・TypeScriptのフロントエンドとPythonのバックエンドで、**PDF・PPTXの登録、ページ単位の一覧・詳細表示と簡単な検索**を作る。画面はAPIを呼び、資料タイトル・著者名・ページの見出し・概要を文字列検索し、著者・タグ・元フォルダで絞り込めるようにする。

過去資料はGoogle Driveから事前にサーバーへ配置されたPDFを取り込む構成を想定する。Drive APIとの直接連携は初期対象に含めない。

## ローカルでの起動

Docker Composeでフロントエンドとバックエンドを起動する。

```bash
docker compose up --build
```

画面は `http://localhost:3000`、APIの接続確認は `http://localhost:3000/api/health`、API仕様の確認は `http://localhost:3000/api/docs` で行う。停止する場合は `docker compose down` を実行する。ホスト側に公開する開発用ポートは `127.0.0.1:3000` のみとする。現在はPDF/PPTXの登録、ページ画像の生成、一覧・検索・詳細表示、元資料のダウンロードに対応している。

バックエンドのPython依存関係は `backend/pyproject.toml` と `backend/uv.lock` で管理し、コンテナのビルド時に `uv sync --locked` でインストールする。

フロントエンドをホストで `npm run dev` から起動する場合は、先にDocker Composeを起動する。`http://localhost:5173` の `/api` は `http://127.0.0.1:3000` を経由して同じバックエンドに接続する。Compose内のWebコンテナは直接APIサービスに接続する。

バックエンドのチェックは `docker compose exec api uv run --group dev ruff check .` と `docker compose exec api uv run --group dev pytest -q` で実行できる。フロントエンドは `frontend/` で `npm run lint` と `npm run build` を実行する。

PDF/PPTXは画面から登録できる。`data/imports/` には事前に取得したPDFをフォルダ階層ごと配置できるが、置くだけではまだ登録されない。フォルダ単位の取り込みは追加予定である。`data/` はGitの管理対象外で、バックエンドには `/data` としてマウントされる。初期運用では研究室メンバーが資料の閲覧・登録・編集を共通で行う。実資料を扱う前に、配信先の到達範囲とブラウザからの更新リクエストの保護を[Issue #30](https://github.com/yamaguchiteppei/nlp_gw_group_b/issues/30)で確認する。

## 機能の展開

| 段階 | 到達点 |
| --- | --- |
| 1. Slide Library | PDF・PPTXを登録し、ページを表示・保存・絞り込みできる |
| 2. 配置済み資料の取り込み | サーバーへ事前配置したPDFを元のフォルダ階層ごと取り込める |
| 3. 検索拡張 | タグ候補・Embedding・画像特徴などを評価して追加する |
| 4. 生成連携 | 検索したスライドを参考に編集可能なPPTXを制作する |

デザイン比較機能は、必要に応じて追加する。

## 設計資料

- [基本設計](docs/architecture.md)：構成、段階的な実装範囲、セキュリティ方針
- [データ設計](docs/data-model.md)：資料・ページ・タグ・フォルダ階層
- [API仕様](docs/api.md)：検索、詳細、PDF/PPTX登録
- [開発への参加方法](docs/CONTRIBUTING.md)：Issue、PR、レビュー、CI
