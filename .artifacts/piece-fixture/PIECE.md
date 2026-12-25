# Add a playable piece

From `slices/threejs`, copy `pieces/pear-saucer.js` to `pieces/<route>.js`.
Keep one default export per file. The shelf, picker, workbench and PNG
builder discover it automatically.

1. Choose a unique `route` such as `tea-cup`. Use lowercase letters, digits
   and hyphens, starting with a letter. Remove the copied `hash` to use the
   route for the packed link, or give it a unique short name. Set `order`
   to 60 to follow the pear (50). Set `row.label` for the picker and
   `row.noun` for the replay prompt.
2. Draw the profile from centre to lip with `row.stops`. Each entry is
   `[progress, radius, height]` in metres with progress from 0 to 1.
   Set `wall`, `baseY` and the two oval scale factors. Keep one tray slot
   and one angle in degrees per shard, including the centre. Six strips
   make seven shards. Keep the centre shard number below 10.
3. Paint each face with a function `(row, size) => Uint8ClampedArray`
   returning a square of RGBA bytes, four per pixel, top row first.
   Set `paint.size` in pixels (default 1024). Supply `inside` and `outside`.
   Use the same function for both to share one image. Omit `paint` for
   plain porcelain.
4. Map a point in metres with `paint.projection({x, y, z}, inside)`.
   Return `[u, v]` in the range 0 to 1 for that face, with 1 at the top
   for v. The kit combines the two faces and uses the outside on the lip.
   Leave any stroke made by gold blank in the painting. Set `paint.wrap` to
   true when u runs once around the wall, so the paint continues past the
   edge of the image.
5. Optionally set `attach` on the export to carry a part on one shard:
   `{shard:2, strap:{path, angle, width, thickness}, colour:{x,y,z}}` sweeps
   one closed rounded band along a smooth curve through `path` in the
   vertical plane at `angle` round the axis; `tube:{path,angle,radius:[root,
   mouth],wall}` is a hollow spout whose path starts inside the pot, so it may
   leave the belly at a slant; `turn` instead turns a profile
   round the axis. Metres, in the same space as the row. The part joins the
   shard as glaze, takes the paint at `colour`, and its silhouette joins the
   shard outline. Use `flowers: false` to hide the sprig.

Everything the row needs is in your file: `strips`, `wall`, `cuts`, `slots`,
`angles`, `ovalX`, `ovalZ`. Run the checks here. With `PIECE_ROW=<route>` they
check your piece alone and need no game assets.

```sh
node test-piece-kit.mjs
node test-piece-rows.mjs
```

Open `mend.html?piece=tea-cup` with your route, or use `#tea-cup` in a
fresh packed build if you kept the default hash.
