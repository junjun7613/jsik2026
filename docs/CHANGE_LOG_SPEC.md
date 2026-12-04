# 変更記録（change log）仕様 v1.0

策定日: 2026-12-04（v0.1 の案を同日に実装。§9 の 4 点は案のとおり決定）
実装: `pipeline/provenance/change_log.py`（記録と復元）、`backfill_change_log.py`（移行）、
`create_rdf_himiko.py`（RDF）。テスト: `pipeline/provenance/tests/`
対象: `_provenance` を書くすべての処理、`create_rdf_himiko.py`、既存データの移行

## 1. 何を直すか

### 1.1 起きていること

RDF は JSON の現時点の状態から毎回作り直される。JSON は「各項目の現在値」と
「各項目を作った処理（1 項目に 1 つ）」しか持たないため、値の移り変わりが RDF に出ない。
例: EDCS-17701284 人物 2 の `career_path[0].position_tier`（v1.0 で `senatorial`、v1.1 で `municipal`）。

| 症状 | 原因 | 規模（2026-12-04 実測） |
|---|---|---|
| v1.1 の後の言明の版がなく、`municipal` が 4 月の `_v0`/`_v1` に入っている | 版の作り方が処理の種類ごとの固定規則（career は v0=抽出・v1=所在地補完だけ）で、各版には現在値を入れるしかない | 分類項目を持つ経歴 17,282 件 |
| v1.0 の行為が RDF にない | 同じ種類の前回の activity を消してから足す（`attach_*_provenance`、各 `register_activity`） | value_history が指す欠落 activity 5,282 件 |
| `position_type` の旧値が RDF に出ない | `HISTORY_FIELD_PREDICATE` にない項目は黙って捨てる | 5,216 件 |
| 再抽出や schema_fix が上書きした値の作り手が誤る | `_act_uri_for_field` が「最初に項目を挙げた activity」を作り手とする | schema_fix と extract が 6 項目を重複して主張: 51,397 件 |

### 1.2 旧値を残す仕組みが三つに分かれている

| 仕組み | 書く処理 | 中身 |
|---|---|---|
| `_provenance.snapshots` | reextract_relationships | 再抽出前の関係リスト（19,347 件） |
| `_provenance.value_history` | classify_position, apply_edits_to_json | 上書き前の値（5,282 件） |
| `activities[].corrected_values` | apply_edits_to_json | 校訂で入れた値の fingerprint |

どれも「この処理がどこをどう変えたか」の一部分だけを、処理ごとに別の形で持っている。

## 2. 方針

**各処理は、自分が変えた箇所と変える前の値を、自分の activity に記録する。**

- activity は追記のみ。消さない・置き換えない。
- 現在値から新しい順に変更を巻き戻せば、どの処理の直後の状態も復元できる。
- RDF の版・作り手・履歴は、すべてこの記録から機械的に作る。種類ごとの固定規則をなくす。
- snapshots / value_history / corrected_values はこの記録から導けるので、新規には書かない（§6 で移行）。

## 3. 記録の形式

activity に `changes` と `after_fp` を加える。既存のキーはそのまま。

```json
{
  "activity_id": "classify_position-v1.1-rulebased-2026-11-22T063618Z",
  "script": "classify_position.py",
  "type": "classify_position",
  "timestamp": "2026-11-22T06:36:18Z",
  "generated_fields": ["career_path[].position_tier", "..."],
  "changes": {
    "add":     ["persons[3].career_path[0].position_canonical"],
    "replace": {"persons[2].career_path[0].position_tier": "senatorial"},
    "remove":  {}
  },
  "after_fp": "3f9a0c1d22be"
}
```

| キー | 意味 |
|---|---|
| `changes.add` | 処理の前には無かったキー・要素のパス。値は持たない（現在値か後の変更から分かる） |
| `changes.replace` | 値を置き換えたパス → **置き換える前の値** |
| `changes.remove` | 削除したパス → **削除した値** |
| `after_fp` | 変更した全パスの処理直後の値をまとめた fingerprint（`field_fingerprint` と同じ方式）。巻き戻し時の整合確認に使う |

- パス記法は `EDIT_DIFF_SPEC.md` §3 と同じ（具体的な添字付き）。
- 配列の長さが変わったときは、配列そのものを 1 つの `replace` として記録する（要素単位で添字を追わない）。
  `apply_edits_to_json` の add/remove だけは仕様どおり要素単位で記録してよい（巻き戻しは逆順なので添字はずれない）。
- **値を一つも変えなかった実行は activity を追加しない。** 同じ分類器を何度実行しても、結果が変わらなければ記録も版も増えない。

### 3.1 量（移行の実測）

移行で付けた変更は add 489,855 件・replace 57,817 件。`_provenance` は **164MB → 238MB**
（JSON を詰めて数えた値。v0.1 の見積もり 20MB を大きく超えた）。
増えた分の多くは、再抽出・復元で置き換えた関係リストの旧値で、`person_relationships` と
その複製 `relationships` の両方を持つため 2 倍になっている。次に多いのが add のパス。
既存の `snapshots` は移行後は changes と重複しているが、消さずに残している（§6）。
エディタへの配信は `_provenance` を除いているので影響しない（`EDIT_DIFF_SPEC.md` §7）。

## 4. 記録の取り方（書き手側）

`_provenance_utils.py` に共通の入口を一つ置き、すべての書き手がそれを通る。

```python
with recorded_act(record, activity):      # 入る時に _provenance 以外を deepcopy
    ...                                   # 処理本体はこれまでどおり record を書き換える
# 出る時に前後を比較して changes / after_fp を作り、変更があれば activities に追記する
```

比較の規則: dict はキー単位で再帰、長さの同じ list は要素単位で再帰、長さの違う list は丸ごと replace、
それ以外は値の比較。書き手が個別に旧値を記録する必要はなくなる（記録漏れが起きない）。
`original_data`（EDCS の史料情報）は記録の対象外。

enrich は 1 碑文に複数の補完をまとめて行うので、`commit_grouped` で変更をパスの型
（generated_fields）ごとに各 enrich activity へ振り分ける。どの型にも合わない変更は
`enrich_other` として残す（捨てない）。人手校訂は、値が変わらなかった場合も
確認の記録として activity を残す（changes は空）。

置き換える箇所:

| ファイル | 今の動作 | 変更 |
|---|---|---|
| `_provenance_utils.py` `attach_extract/enrich/schema_fix_provenance` | 同じ type を消して追加 | `recorded_act` に置き換え。消さない |
| `classify_position.py` / `classify_social_status.py` / `classify_object_category.py` / `classify_object_category_llm.py` の `register_activity` | 同じ type を消して追加 | 同上 |
| `classify_position.py`, `apply_edits_to_json.py` の `record_superseded_value` 呼び出し | value_history に追記 | 削除（changes が兼ねる） |
| `apply_edits_to_json.py` の `corrected_values` | 校訂値の fingerprint | 当面は残す（`compute_assessment_status.py` が読む）。changes から導く形に後で移す |
| reextract の `snapshots` 書き込み | 旧関係リストを保存 | スクリプトは現存しない。`restore_community_relationships.py` は再抽出の changes から旧リストを読む |
| `restore_community_relationships.py`, `dedupe_place_copies.py`, `validation/fix_and_export.py` | 各自で activity を扱う | `recorded_act` を通す |

## 5. RDF の作り方（`create_rdf_himiko.py`）

### 5.1 状態の復元

activity を時刻順に並べ、現在値から新しい順に `changes` を巻き戻して、各 activity の直後の状態を得る。
巻き戻す前に、現在の値から計算した fingerprint を `after_fp` と照合する。一致しなければ記録の外で値が
変わったことになるので、その碑文はそこより前の版を作らず警告する（黙って作らない）。

### 5.2 言明の版

- 言明ごとに範囲（パスの接頭辞）を決める。例: 経歴 = `persons[p].career_path[c]`、恵与 = `persons[p].benefactions[b]`、関係 = `person_relationships[r]`。
- その範囲に変更を含む activity ごとに 1 版を作る。中身はその activity の直後の状態。
- 新しい版は `prov:wasRevisionOf` で前の版を、`hmkia:generatedBy` でその activity を指す。
- 版番号は範囲内の変更の順に振る。今の固定の番号（benefaction の v0〜v3 など）は使わない。
- 中身（出力する述語と値）が前の版と同じになる activity は版を作らない。RDF に出ない
  項目だけを変えた activity（対象物の分割だけ、など）は版にならない。
- 関係はリストごと作り直されることがあるので、位置ではなく
  (source, target_person, target_community) と property で前の時点の関係を探す。
  再抽出で初めて現れた関係は再抽出が作り手になり、再抽出で消えて
  restore_community_relationships で戻された関係は抽出の版のまま残る。

例（EDCS-17701284 の `career/2`）:

| 版 | 作った行為 | positionTier | location |
|---|---|---|---|
| `_v0` | 抽出 2026-04-21 | なし | なし |
| `_v1` | 所在地補完 2026-04-22 | なし | "…[K(arthaginis)]" |
| `_v2` | 分類 v1.0 2026-10-17 | tier_senatorial | 同上 |
| `_v3` | 分類 v1.1 2026-11-22 | tier_municipal | 同上 |

### 5.3 参照（人物・共同体）の属性

EntityReference は多くの言明から参照されるので URI は変えない（現状どおり）。
現在値は参照に置き、置き換えられた値は履歴グラフに `prov:Entity` として出す。履歴は
復元した前後の状態の比較から作る。述語の対応表（`HISTORY_FIELD_PREDICATE`）にあるスカラー値は
その述語で、それ以外（リスト・dict、対応のない属性）は `prov:value` に JSON で入れ
`rdfs:label` に属性の型を書く（v0.1 の「警告して止める」はやめ、どの属性も捨てない）。
言明の範囲に入る項目（経歴・寄進）は版で表されるので、履歴グラフには出さない。

### 5.4 作り手と `hmkia:revises`

- ある値の作り手 = その値のパス（またはその祖先のパス）を最後に変えた activity。`_act_uri_for_field` と `_field_owner_activity` をこの規則に替える。
- `hmkia:revises` は「この行為が値を置き換えた・消した相手の行為」を指す（例: v1.1 → v1.0）。
  値を足しただけの行為は、作成行為を指す。時刻の並びは `hmkia:hasDate` で分かるので、直前の行為への連鎖はやめる。
- 作成行為（`InterpretationCreationAct`）は抽出だけ。再抽出は前の関係を置き換える更新行為になる
  （以前は作成行為として扱っていた）。

## 6. 既存データの移行

`backfill_change_log.py`（新規）で、今ある記録から changes を組み立てる。分かるものだけを埋め、
推定したものには印を付ける。

| 材料 | 埋められるもの |
|---|---|
| value_history | 欠けた activity（分類 v1.0 など）を `restored: true` で復元。旧値を `replace` に入れる |
| snapshots | reextract_relationships の `replace`（旧関係リスト） |
| generated_fields と現在値 | extract 以外が作った項目を `add` として推定（`changes_inferred: true`） |

**埋められないもの**（`changes_complete: false` を付け、版を作らない）:

- schema_fix が上書きした値（extract と同じ 6 項目、51,397 件）。旧値がどこにも残っていない。
- 各処理を再実行したときに消えた、それより前の実行の記録。
- 分類 v1.0 と v1.1 で値が変わらなかった項目は、v1.0 が作ったとみなす（どちらが先に付けたかの記録はない）。

移行後の記録は「移行時点より前は推定を含む、以後は正確」になる。論文ではこの境目を書く。

### 6.1 移行の結果（2026-12-04 実行）

| 項目 | 件数 |
|---|---:|
| 対象レコード | 51,941 |
| 作成（extract）| 51,397 |
| 復元した activity（分類 v1.0 など） | 2,075 |
| changes を推定で埋めた activity | enrich 120,720 / 分類 25,180 / 再抽出 19,349 / 復元 6,704 |
| 埋められなかった activity | schema_fix 51,941 / 再抽出 2（snapshots なし） |
| 何も変えていないとみなした分類 v1.1 | 2,018 |
| 巻き戻しが整合しないレコード | 0 |

移行前のコーパスは `pipeline/provenance/backups/` に置いた（git 管理外）。
旧方式と新方式で、最新版の中身（`hmkp:mentions` が指す言明の述語と値）が同じことを
全地名で比べて確かめた（§7）。

## 7. 影響を受けるもの

| 対象 | 影響 |
|---|---|
| Fuseki | 版の数が変わるので全件入れ替え（DB 作り直しの手順で） |
| `network_analysis/chen_method/` の 4 本 | 最新版を `FILTER NOT EXISTS { ?newer prov:wasRevisionOf ?s }` で選んでいるので変更不要。古い版に古い値が入るようになるため、この条件を外すと結果が変わる |
| 判定の状態（`ASSESSMENT_STATUS_SPEC.md`） | URI でなく値の fingerprint で結んでいるので影響なし |
| `ai_epigraphy_editor` | JSON を読み、`_provenance` は配信しないので影響なし |
| 版の数 | 増えるのは値が変わった言明だけ。移行で経歴の版が約 1.7 万件増える（身分・恵与対象の分類による版は未集計） |

## 8. 作業の順序

1. `_provenance_utils.py`: 比較・`recorded_act`・巻き戻しを実装し、テストする（巻き戻した状態が処理前と一致すること）。
2. 書き手（§4 の表）を `recorded_act` に移す。activity を消す処理をなくす。
3. `backfill_change_log.py` を dry-run で走らせ、埋めた件数・埋められなかった件数を出す。
4. `create_rdf_himiko.py` を §5 に替える。EDCS-17701284 で §5.2 の表どおりになることを確かめる。
5. Fuseki を全件入れ替え、件数を照合する。
6. 論文の図（`docs/figures/plot_provenance_revision.py`）を実際の出力から描き直す。

## 9. 決めること

1. 値を変えなかった実行を記録しない（§3）でよいか。「v1.1 でも同じ結果を確認した」ことを残したい場合は、変更なしの activity を別の形で残す必要がある。
2. `hmkia:revises` の意味を「置き換えた相手」に変える（§5.4）か、今の「直前の行為」を残すか。
3. 変更記録を各レコードの `_provenance` に置く（本案）か、地名ごとの別ファイルにするか。本案はレコードと記録が同じ書き込みで更新されるので食い違わない。
4. §6 の推定を含む移行で進めてよいか。
