#!/usr/bin/env python
import dash
import dash_bootstrap_components as dbc


app = dash.Dash(
    __name__,
    use_pages=True,
    external_stylesheets=[dbc.themes.DARKLY],
)

navbar = dbc.NavbarSimple(
    dbc.Nav(
        [
            dbc.NavLink(page["name"], href=page["path"])
            for page in dash.page_registry.values()
            if page.get("top_nav")
        ],
    ),
    brand="MARTAS viewer",
    color="#161b22",
    dark=True,
    className="mb-1 border-bottom border-secondary",
)


app.layout = dbc.Container(
    [navbar, dash.page_container],
    fluid=True,
    className="p-0 bg-dark text-light",
    style={"height": "100vh", "overflow": "hidden", "display": "flex", "flexDirection": "column"},
)


if __name__ == "__main__":
    app.run(host="0.0.0.0", debug=False)