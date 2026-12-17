# Interface decisions

## Unavailable actions

Keep relevant actions in their usual position. People should be able to see which tasks their team can perform without clicking through to an error page.

| Situation | Example | Behaviour |
| --- | --- | --- |
| The action is available | An Editor can enter data in an open period. | Enable the action. |
| The user's role prevents it | A Reader can view patients but cannot submit data. | Grey out the control and explain the role restriction. |
| The audit stage prevents it | The selected period is closed and the user lacks permission to edit it. | Grey out the control and explain that the period is closed. Honour authorised exceptions. |
| The action does not apply | There is no previous submission to copy. | Omit the copy action. |

Only show actions and data the user is permitted to know about. Check the effective permissions for the selected unit and period on the server before acting. Use the same decision to render the control.

Use a native disabled button without a navigation target. A grey link with a working destination can still be activated from the keyboard. Keep the label legible and provide a visible explanation linked with `aria-describedby`. A group of controls can share one explanation. Hover text can repeat it, but someone using touch or a keyboard must be able to read it too.

## Checking a change

Use synthetic data. Compare an authorised user with a restricted user in open and closed periods. Check that unavailable controls cannot be activated, that the explanation remains visible on a narrow screen and that authorised users can finish the task. Test server-side refusal independently of the rendered control and verify that refusal leaves data unchanged.
