defmodule Sleepers.MixProject do
  use Mix.Project

  def project do
    [
      app: :sleepers,
      version: "0.1.0",
      elixir: "~> 1.20",
      start_permanent: false,
      deps: [],
      releases: [sleepers: [include_erts: true, strip_beams: true]]
    ]
  end

  def application, do: [extra_applications: [:logger]]
end
