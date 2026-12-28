# renderers/

One renderer per tunnel engine. Each takes the core's neutral user/route
model and produces that engine's config. sing-box is renderer number one;
xray is the tested hot spare. Adding an engine means adding a renderer
here, never touching the core.
