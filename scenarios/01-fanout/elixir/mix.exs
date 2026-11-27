defmodule Fanout.MixProject do
  use Mix.Project

  def project do
    [
      app: :fanout,
      version: "0.1.0",
      elixir: "~> 1.20",
      start_permanent: false,
      deps: deps(),
      releases: [fanout: [include_erts: true, strip_beams: true]]
    ]
  end

  def application, do: [extra_applications: [:logger]]

  defp deps, do: [{:finch, "~> 0.20"}]
end
