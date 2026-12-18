import { Component, type ReactNode } from "react"

type Props = {
  /** What the part is called, to say which could not be shown. */
  name: string
  /** What it shows. When Hobo sends it anew, the part is tried again. */
  data: unknown
  children: ReactNode
}

/** One part of the page, or in its place a line saying it could not be shown. React
 * takes away the whole page when any part of it fails, and one turn of a shape the
 * page did not expect left it blank, up to the header. */
export class Guard extends Component<Props, { failed: string | null }> {
  state: { failed: string | null } = { failed: null }

  static getDerivedStateFromError(error: unknown) {
    return { failed: error instanceof Error ? error.message : String(error) }
  }

  componentDidUpdate(before: Props) {
    if (this.state.failed !== null && before.data !== this.props.data) {
      this.setState({ failed: null })
    }
  }

  render() {
    if (this.state.failed === null) return this.props.children
    return (
      <div
        role="alert"
        className="rounded-xl border border-destructive/50 px-5 py-4 text-destructive"
      >
        {this.props.name} cannot be shown: {this.state.failed}
      </div>
    )
  }
}
